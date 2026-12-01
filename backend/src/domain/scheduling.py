"""Stochastic zone staffing for the pre-market unloading crew.

Every stall either needs a standby helper or does not. The probability of each
outcome comes from the backfill model. A zone is "fully staffed" when, at every
instant of the unloading horizon, the number of stalls that need a helper does
not exceed the number of helpers on shifts assigned to that zone.

Because stalls belong to exactly one zone and helpers are assigned per zone,
zones are independent: the probability that the whole market is fully staffed is
the product of the per-zone probabilities. The optimiser only reassigns zones of
shifts that have not started; started shifts are pinned to their current zone,
so total labour minutes are preserved.

Small zones are evaluated exactly (subset enumeration). Larger zones fall back
to a fixed-seed, paired Monte-Carlo estimate; the same uniform draws are reused
for every candidate schedule, which keeps comparisons between candidates stable
and reproducible.
"""

from dataclasses import dataclass
from typing import Iterable

import numpy as np

from src.domain.numeric import number


SUCCESS_THRESHOLD = 0.9
EXACT_STALL_LIMIT = 14
MAX_ENUMERATED_CANDIDATES = 20_000
DEFAULT_DRAWS = 8_192
DEFAULT_SEED = 760
MIN_DRAWS = 64
MAX_DRAWS = 20_000
MAX_UNLOAD_MINUTES = 150
MAX_HORIZON_MINUTES = 1_440


@dataclass(frozen=True)
class Stall:
    id: str
    zone: str
    start: int
    minutes: int
    probability: float


@dataclass(frozen=True)
class Shift:
    id: str
    zone: str
    start: int
    end: int
    started: bool = False

    @property
    def work_minutes(self) -> int:
        return self.end - self.start


def validate(zones: Iterable[str], stalls: Iterable[Stall], shifts: Iterable[Shift]) -> None:
    zones = list(zones)
    stalls = list(stalls)
    shifts = list(shifts)
    if not zones:
        raise ValueError("At least one unloading zone is required.")
    if len(set(zones)) != len(zones):
        raise ValueError("Zone names must be unique.")
    known = set(zones)
    seen: set[str] = set()
    for stall in stalls:
        if stall.id in seen:
            raise ValueError(f"Duplicate stall id: {stall.id}.")
        seen.add(stall.id)
        if stall.zone not in known:
            raise ValueError(f"Stall {stall.id} references an unknown zone.")
        if stall.start < 0 or stall.start > MAX_HORIZON_MINUTES:
            raise ValueError(f"Stall {stall.id} has an unloading start outside the market day.")
        if stall.minutes < 0 or stall.minutes > MAX_UNLOAD_MINUTES:
            raise ValueError(f"Stall {stall.id} has an invalid unloading duration.")
        if not 0.0 <= stall.probability <= 1.0:
            raise ValueError(f"Stall {stall.id} has a probability outside [0, 1].")
    seen = set()
    for shift in shifts:
        if shift.id in seen:
            raise ValueError(f"Duplicate shift id: {shift.id}.")
        seen.add(shift.id)
        if shift.zone not in known:
            raise ValueError(f"Shift {shift.id} references an unknown zone.")
        if shift.start < 0 or shift.end > MAX_HORIZON_MINUTES or shift.end <= shift.start:
            raise ValueError(f"Shift {shift.id} has an invalid working window.")
    if not shifts:
        raise ValueError("At least one helper shift is required.")


def total_work_minutes(shifts: Iterable[Shift]) -> int:
    return sum(shift.work_minutes for shift in shifts)


def _profile(stalls: list[Stall], intervals: list[tuple[int, int]]):
    """Return coverage, supply, event times and bin widths for one zone."""
    points: set[int] = set()
    for stall in stalls:
        if stall.minutes > 0:
            points.add(stall.start)
            points.add(stall.start + stall.minutes)
    for start, end in intervals:
        points.add(start)
        points.add(end)
    times = sorted(points)
    width = np.zeros(len(times), dtype=np.int64)
    for index in range(len(times) - 1):
        width[index] = times[index + 1] - times[index]
    coverage = np.zeros((len(times), len(stalls)), dtype=np.int16)
    for column, stall in enumerate(stalls):
        if stall.minutes <= 0:
            continue
        for row, moment in enumerate(times):
            if stall.start <= moment < stall.start + stall.minutes:
                coverage[row, column] = 1
    supply = np.zeros(len(times), dtype=np.int16)
    for row, moment in enumerate(times):
        supply[row] = sum(1 for start, end in intervals if start <= moment < end)
    return coverage, supply, np.asarray(times, dtype=np.int64), width


def _exact_probability(coverage, supply, probabilities) -> float:
    """Probability that demand never exceeds supply, by pruned enumeration."""
    stalls = coverage.shape[1]
    demand = np.zeros(coverage.shape[0], dtype=np.int16)
    total = 0.0

    def walk(column: int, weight: float) -> None:
        nonlocal total, demand
        if weight == 0.0:
            return
        if column == stalls:
            total += weight
            return
        vector = coverage[:, column]
        probability = probabilities[column]
        walk(column + 1, weight * (1.0 - probability))
        if probability > 0.0 and bool(np.all(demand + vector <= supply)):
            demand += vector
            walk(column + 1, weight * probability)
            demand -= vector

    walk(0, 1.0)
    return total


def _demand(coverage, needed):
    """Per-draw, per-instant demand from a (draws, stalls) needs matrix."""
    return needed.astype(np.int16) @ coverage.T


def _monte_carlo_probability(coverage, supply, needed):
    demand = _demand(coverage, needed)
    return float(np.all(demand <= supply, axis=1).mean()), demand


class _Evaluator:
    """Cache per-zone probabilities keyed by the zone's supply intervals."""

    def __init__(self, zones, stalls, shifts, draws, seed):
        self.zones = sorted(zones)
        self.shifts = list(shifts)
        self.draws = draws
        self.by_zone = {zone: [s for s in stalls if s.zone == zone] for zone in self.zones}
        ordered = sorted(s.id for s in stalls)
        uniforms = np.random.default_rng(seed).random((draws, len(ordered)))
        index = {stall_id: position for position, stall_id in enumerate(ordered)}
        self.uniform = {stall.id: uniforms[:, index[stall.id]] for stall in stalls}
        self.probability = {stall.id: stall.probability for stall in stalls}
        self.memo: dict = {}
        self.columns: dict = {}
        self.method = "exact"

    def _needed(self, zone):
        if zone not in self.columns:
            stalls = self.by_zone[zone]
            if not stalls:
                self.columns[zone] = np.zeros((self.draws, 0), dtype=bool)
            else:
                self.columns[zone] = np.column_stack(
                    [self.uniform[stall.id] < stall.probability for stall in stalls]
                )
        return self.columns[zone]

    def zone_probability(self, zone: str, intervals: list[tuple[int, int]]) -> float:
        key = (zone, tuple(sorted(intervals)))
        if key in self.memo:
            return self.memo[key]
        stalls = self.by_zone[zone]
        if not stalls:
            value = 1.0
        else:
            coverage, supply, _, _ = _profile(stalls, intervals)
            probabilities = [stall.probability for stall in stalls]
            if len(stalls) <= EXACT_STALL_LIMIT:
                value = _exact_probability(coverage, supply, probabilities)
            else:
                self.method = "monte_carlo"
                value, _ = _monte_carlo_probability(coverage, supply, self._needed(zone))
        self.memo[key] = value
        return value

    def assignment_probability(self, assignment: dict[str, str]):
        intervals: dict[str, list[tuple[int, int]]] = {zone: [] for zone in self.zones}
        for shift in self.shifts:
            intervals[assignment[shift.id]].append((shift.start, shift.end))
        per_zone = {}
        product = 1.0
        for zone in self.zones:
            value = self.zone_probability(zone, intervals[zone])
            per_zone[zone] = value
            product *= value
        return product, per_zone


def _intervals_by_zone(zones, shifts, assignment):
    intervals: dict[str, list[tuple[int, int]]] = {zone: [] for zone in zones}
    for shift in shifts:
        intervals[assignment[shift.id]].append((shift.start, shift.end))
    return intervals


def _zone_gap(model, stalls, intervals):
    if not stalls:
        return {"probability": 1.0, "shortfall_probability": 0.0,
                "expected_shortfall_minutes": 0.0, "worst_start": None,
                "worst_expected_shortfall_minutes": 0.0}
    coverage, supply, times, width = _profile(stalls, intervals)
    needed = np.column_stack([model.uniform[stall.id] < stall.probability for stall in stalls])
    demand = _demand(coverage, needed)
    deficit = np.maximum(demand - supply, 0)
    per_bin = (deficit * width).mean(axis=0)
    expected = float(per_bin.sum())
    shortfall_probability = float(np.any(deficit > 0, axis=1).mean())
    worst = int(np.argmax(per_bin)) if len(per_bin) else 0
    return {
        "shortfall_probability": number(shortfall_probability),
        "expected_shortfall_minutes": round(expected, 3),
        "worst_start": int(times[worst]) if expected > 0 else None,
        "worst_expected_shortfall_minutes": round(float(per_bin[worst]), 3) if expected > 0 else 0.0,
    }


def _gap(model, zones, assignment, per_zone):
    intervals = _intervals_by_zone(zones, model.shifts, assignment)
    reports = {}
    worst_zone = None
    worst_value = -1.0
    overall = 1.0
    for zone in zones:
        report = _zone_gap(model, model.by_zone[zone], intervals[zone])
        report["probability"] = number(per_zone[zone])
        reports[zone] = report
        overall *= per_zone[zone]
        if report["expected_shortfall_minutes"] > worst_value:
            worst_value = report["expected_shortfall_minutes"]
            worst_zone = zone
    return {
        "probability": number(overall),
        "threshold": SUCCESS_THRESHOLD,
        "zones": reports,
        "worst_zone": worst_zone,
    }


def solve(zones, stalls, shifts, current=None, parameters=None):
    """Find the zone assignment with the highest probability of full staffing.

    ``current`` maps shift id to the zone it is currently assigned to; started
    shifts are pinned there. When the best assignment still falls below the
    success threshold, the current schedule is retained and a deficit report is
    returned instead.
    """
    zones = list(zones)
    stalls = list(stalls)
    shifts = list(shifts)
    validate(zones, stalls, shifts)
    parameters = parameters or {}
    draws = int(parameters.get("sample_draws", DEFAULT_DRAWS))
    seed = int(parameters.get("sample_seed", DEFAULT_SEED))
    if not MIN_DRAWS <= draws <= MAX_DRAWS:
        raise ValueError(f"sample_draws must be between {MIN_DRAWS} and {MAX_DRAWS}.")

    current = current or {}
    base = {shift.id: current.get(shift.id, shift.zone) for shift in shifts}
    model = _Evaluator(zones, stalls, shifts, draws, seed)
    base_probability, base_per_zone = model.assignment_probability(base)

    pinned = {shift.id: base[shift.id] for shift in shifts if shift.started}
    movable = sorted(shift.id for shift in shifts if not shift.started)
    ordered_zones = sorted(zones)

    # Pinned zones are fixed; the search only varies movable shifts.
    def with_pinned(choices):
        full = {**base, **choices}
        full.update(pinned)
        return full

    best_probability = -1.0
    best_assignment = dict(base)
    search = "fixed"
    if movable:
        if len(ordered_zones) ** len(movable) <= MAX_ENUMERATED_CANDIDATES:
            search = "exhaustive"

            def walk(index, choices):
                nonlocal best_probability, best_assignment
                if index == len(movable):
                    full = with_pinned(choices)
                    value, _ = model.assignment_probability(full)
                    if value > best_probability:
                        best_probability, best_assignment = value, full
                    return
                shift_id = movable[index]
                for zone in ordered_zones:
                    choices[shift_id] = zone
                    walk(index + 1, choices)
                choices.pop(shift_id, None)

            walk(0, {})
        else:
            search = "hill_climb"
            assignment = with_pinned({})
            value, _ = model.assignment_probability(assignment)
            improved = True
            while improved:
                improved = False
                for shift_id in movable:
                    for zone in ordered_zones:
                        if zone == assignment[shift_id]:
                            continue
                        trial = with_pinned({**assignment, shift_id: zone})
                        trial_value, _ = model.assignment_probability(trial)
                        if trial_value > value:
                            assignment, value = trial, trial_value
                            improved = True
                            break
                    if improved:
                        break
            best_probability, best_assignment = value, assignment
    else:
        best_probability = base_probability

    retained = best_probability < SUCCESS_THRESHOLD
    if retained:
        chosen, chosen_probability, chosen_per_zone = base, base_probability, base_per_zone
        gap = _gap(model, ordered_zones, chosen, chosen_per_zone)
    else:
        chosen = {**base, **best_assignment}
        chosen_probability, chosen_per_zone = model.assignment_probability(chosen)
        gap = None

    return {
        "assignments": {shift.id: chosen[shift.id] for shift in shifts},
        "probability": number(chosen_probability),
        "retained": retained,
        "threshold": SUCCESS_THRESHOLD,
        "best_probability": number(best_probability),
        "zone_probabilities": {zone: number(chosen_per_zone[zone]) for zone in ordered_zones},
        "gap": gap,
        "total_shift_minutes": total_work_minutes(shifts),
        "probability_method": model.method,
        "search_method": search,
        "sample_draws": draws,
        "sample_seed": seed,
    }
