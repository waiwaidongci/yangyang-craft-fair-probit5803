"""The scheduling optimiser: gating, pinning, labour conservation, exactness."""
import itertools

import pytest

from src.domain.scheduling import (
    SUCCESS_THRESHOLD,
    Shift,
    Stall,
    _exact_probability,
    _profile,
    solve,
    total_work_minutes,
)


def test_extra_helpers_make_zone_certain():
    stalls = [Stall("s1", "A", 0, 30, 0.5)]
    shifts = [Shift("h1", "A", 0, 60), Shift("h2", "A", 0, 60)]
    result = solve(["A"], stalls, shifts)
    assert result["probability"] == 1.0
    assert result["retained"] is False
    assert result["assignments"] == {"h1": "A", "h2": "A"}


def test_one_helper_cannot_cover_two_simultaneous_stalls():
    stalls = [Stall("s1", "A", 0, 30, 0.9), Stall("s2", "A", 0, 30, 0.9)]
    shifts = [Shift("h1", "A", 0, 60)]
    result = solve(["A"], stalls, shifts)
    # One helper is enough unless both stalls need one: 1 - 0.9 * 0.9.
    assert result["probability"] == pytest.approx(0.19)
    assert result["retained"] is True
    assert result["gap"] is not None


def test_below_threshold_retains_original_and_reports_gap():
    stalls = [Stall("s1", "A", 0, 30, 0.99), Stall("s2", "A", 0, 30, 0.99)]
    shifts = [Shift("h1", "B", 0, 60)]
    current = {"h1": "B"}
    result = solve(["A", "B"], stalls, shifts, current=current)
    # No single helper can ever cover both stalls at once, so the best possible
    # assignment is far below the gate and the original is retained.
    assert result["retained"] is True
    assert result["assignments"] == current
    assert result["gap"]["worst_zone"] == "A"
    assert result["gap"]["zones"]["A"]["expected_shortfall_minutes"] > 0


def test_optimiser_moves_an_idle_shift_to_cover_a_busy_zone():
    stalls = [Stall("s1", "A", 0, 120, 0.6), Stall("s2", "A", 0, 120, 0.6)]
    shifts = [Shift("h1", "A", 0, 120), Shift("h2", "B", 0, 120)]
    result = solve(["A", "B"], stalls, shifts, current={"h1": "A", "h2": "B"})
    assert result["retained"] is False
    assert result["zone_probabilities"]["A"] == 1.0
    assert result["assignments"]["h1"] == "A"
    assert result["assignments"]["h2"] == "A"


def test_started_shifts_are_pinned_and_labour_is_conserved():
    # Zone A has a second helper shift and B has a demanding stall.
    stalls = [Stall("s1", "A", 0, 120, 0.9), Stall("s2", "B", 0, 120, 0.9)]
    shifts = [Shift("h1", "A", 0, 120, started=True), Shift("h2", "A", 0, 60)]
    # A needs both shifts to be covered; B needs one. With h1 pinned to A, moving
    # h2 to B covers B and leaves A partly uncovered. The optimiser must pick the
    # joint maximum, and labour never changes.
    result = solve(["A", "B"], stalls, shifts, current={"h1": "A", "h2": "A"})
    assert result["assignments"]["h1"] == "A"  # pinned, never moves
    assert result["total_shift_minutes"] == total_work_minutes(shifts) == 180
    assert set(result["assignments"].values()) <= {"A", "B"}


def test_started_shift_cannot_be_moved_to_help():
    stalls = [Stall("s1", "B", 0, 120, 0.99)]
    shifts = [Shift("h1", "A", 0, 120, started=True)]
    result = solve(["A", "B"], stalls, shifts, current={"h1": "A"})
    assert result["assignments"]["h1"] == "A"
    assert result["retained"] is True
    assert result["gap"]["worst_zone"] == "B"


def test_zone_and_labour_are_unchanged_for_single_zone():
    stalls = [Stall("s1", "A", 0, 30, 0.5)]
    shifts = [Shift("h1", "A", 10, 70)]
    result = solve(["A"], stalls, shifts, current={"h1": "A"})
    assert result["assignments"] == {"h1": "A"}
    assert result["total_shift_minutes"] == 60


def test_exact_enumeration_matches_brute_force():
    stalls = [Stall("s1", "A", 0, 20, 0.5), Stall("s2", "A", 10, 20, 0.7),
              Stall("s3", "A", 25, 20, 0.3)]
    intervals = [(0, 60)]
    coverage, supply, _, _ = _profile(stalls, intervals)
    probabilities = [0.5, 0.7, 0.3]
    exact = _exact_probability(coverage, supply, probabilities)
    brute = 0.0
    for mask in itertools.product([0, 1], repeat=3):
        weight = 1.0
        for bit, probability in zip(mask, probabilities):
            weight *= probability if bit else 1 - probability
        demand = coverage[:, [i for i, bit in enumerate(mask) if bit]].sum(axis=1) if any(mask) else 0
        total = coverage.sum(axis=1) * 0
        total = demand
        if all(total <= supply):
            brute += weight
    assert exact == pytest.approx(brute)


def test_threshold_is_ninety_percent():
    assert SUCCESS_THRESHOLD == 0.9


def test_probability_above_threshold_is_not_retained():
    # Two low-risk stalls share one helper; success needs only that they are not
    # both demanding at once: 1 - 0.1 * 0.1 = 0.99, comfortably over the gate.
    stalls = [Stall("s1", "A", 0, 10, 0.1), Stall("s2", "A", 5, 10, 0.1)]
    shifts = [Shift("h1", "A", 0, 60)]
    result = solve(["A"], stalls, shifts)
    assert result["probability"] == pytest.approx(0.99)
    assert result["retained"] is False
    assert result["gap"] is None
