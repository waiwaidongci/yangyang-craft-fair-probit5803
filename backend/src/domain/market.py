"""Deterministic market-day projection over an ordered event stream.

A market day is described once (zones, stalls, helper shifts, same-venue
history). Everything after that is an event: either a stall confirming whether
it needs a standby helper, or a helper shift actually starting.

Both kinds of event are registered with a monotonically increasing sequence
number. The projection is a pure fold over that order, so late confirmations and
shift starts that race in wall-clock time still produce one fixed result: the
order in which they were registered. Because confirmations and shift starts
share the ordering, a confirmation registered before a shift start influences
the zone that shift was pinned to, while one registered after it can only move
shifts that have not started yet (``已开工的班守原区``).

The projection state is small and JSON-serialisable so a service can persist it
and advance one event at a time, yet ``replay`` reproduces the same state from
scratch for auditing and tests.
"""

from src.domain import standby
from src.domain.scheduling import Shift, Stall, solve


STALL_FEATURES = ("confirmation_age_days", "past_occupancy", "unload_minutes")


def _stall_profile(stall):
    return {field: stall[field] for field in STALL_FEATURES}


def _resolved_history(history, stalls_by_id, resolved):
    rows = list(history)
    for stall_id, value in resolved.items():
        stall = stalls_by_id[stall_id]
        rows.append({**_stall_profile(stall), "needs_standby": int(value), "observed": 1})
    return rows


def probabilities(history, stalls, resolved):
    """Current standby probability for every stall.

    Pending stalls are scored by the refitted model; resolved stalls keep the
    outcome they confirmed (1 or 0), since a confirmed need is certain.
    """
    pending = [stall for stall in stalls if stall["id"] not in resolved]
    estimates = standby.predict(_resolved_history(history, {s["id"]: s for s in stalls}, resolved), pending)
    values = {}
    for stall in stalls:
        if stall["id"] in resolved:
            values[stall["id"]] = float(int(resolved[stall["id"]]))
        else:
            values[stall["id"]] = estimates[stall["id"]]
    return values


def _scheduling_inputs(config, values, assignment, started):
    stalls = [
        Stall(
            id=stall["id"],
            zone=stall["zone"],
            start=int(stall["unload_start"]),
            minutes=int(stall["unload_minutes"]),
            probability=float(values[stall["id"]]),
        )
        for stall in config["stalls"]
    ]
    shifts = [
        Shift(
            id=shift["id"],
            zone=assignment.get(shift["id"], shift["zone"]),
            start=int(shift["start"]),
            end=int(shift["end"]),
            started=shift["id"] in started,
        )
        for shift in config["shifts"]
    ]
    return stalls, shifts


def _plan(config, values, assignment, started):
    stalls, shifts = _scheduling_inputs(config, values, assignment, started)
    return solve(config["zones"], stalls, shifts, current=assignment)


def initial_state(config):
    """Schedule the pre-market plan from the pure model estimates."""
    states = []
    for stall in config["stalls"]:
        states.append({
            "id": stall["id"], "zone": stall["zone"], "unload_start": int(stall["unload_start"]),
            "unload_minutes": int(stall["unload_minutes"]),
            "confirmation_age_days": stall["confirmation_age_days"],
            "past_occupancy": stall["past_occupancy"],
        })
    values = probabilities(config["history"], states, {})
    assignment = {shift["id"]: shift["zone"] for shift in config["shifts"]}
    plan = _plan(config, values, assignment, {})
    return {
        "resolved": {},
        "started": {},
        "assignment": plan["assignments"],
        "probabilities": values,
        "pending": [stall["id"] for stall in config["stalls"]],
        "plan": plan,
        "events_applied": 0,
    }


def _rebuild(state, config, assignment, started):
    resolved = state["resolved"]
    values = probabilities(config["history"], config["stalls"], resolved)
    plan = _plan(config, values, assignment, started)
    return {
        "resolved": dict(resolved),
        "started": dict(started),
        "assignment": plan["assignments"],
        "probabilities": values,
        "pending": [stall["id"] for stall in config["stalls"] if stall["id"] not in resolved],
        "plan": plan,
        "events_applied": state["events_applied"] + 1,
    }


def repeats(state, event):
    """True when an event restates an outcome already recorded in ``state``.

    Re-sending the same confirmation (same stall, same outcome) or starting a
    shift that has already started is a retry, not a new change; callers must
    not apply it again or allocate a new sequence number.
    """
    if event["kind"] == "confirmation":
        stall_id = event["stall_id"]
        return (stall_id in state["resolved"]
                and int(state["resolved"][stall_id]) == int(event["needs_standby"]))
    if event["kind"] == "shift_start":
        return event["shift_id"] in state["started"]
    return False


def apply_event(config, state, event):
    """Advance the projection by one new (non-duplicate) event."""
    kind = event["kind"]
    stalls_by_id = {stall["id"]: stall for stall in config["stalls"]}
    shifts_by_id = {shift["id"]: shift for shift in config["shifts"]}
    if kind == "confirmation":
        stall_id = event["stall_id"]
        if stall_id not in stalls_by_id:
            raise ValueError(f"Unknown stall: {stall_id}.")
        if stall_id in state["resolved"]:
            raise ValueError(
                f"Stall {stall_id} has already confirmed a different outcome; "
                "retry the original confirmation to no-op."
            )
        resolved = dict(state["resolved"])
        resolved[stall_id] = int(event["needs_standby"])
        staged = {**state, "resolved": resolved}
        return _rebuild(staged, config, state["assignment"], state["started"])
    if kind == "shift_start":
        shift_id = event["shift_id"]
        if shift_id not in shifts_by_id:
            raise ValueError(f"Unknown shift: {shift_id}.")
        if shift_id in state["started"]:
            raise ValueError(f"Shift {shift_id} has already started.")
        started = dict(state["started"])
        # Pin to the zone the shift holds in the live schedule at registration time.
        started[shift_id] = state["assignment"][shift_id]
        return _rebuild(state, config, state["assignment"], started)
    raise ValueError(f"Unknown event kind: {kind!r}.")


def replay(config, events):
    state = initial_state(config)
    for event in events:
        state = apply_event(config, state, event)
    return state


def validate_plan(config):
    """Reject an internally inconsistent day before it is stored.

    Fitting the standby model needs a usable same-venue history; Z/H duplicate
    ids and unknown zones are caught by the scheduler. Zone names are checked
    here so an empty or duplicated zone list fails fast.
    """
    zones = config["zones"]
    if len(set(zones)) != len(zones):
        raise ValueError("Zone names must be unique.")
    for stall in config["stalls"]:
        if stall["zone"] not in zones:
            raise ValueError(f"Stall {stall['id']} references an unknown zone.")
    for shift in config["shifts"]:
        if shift["zone"] not in zones:
            raise ValueError(f"Shift {shift['id']} references an unknown zone.")
    initial_state(config)


class Ledger:
    """In-order event ledger with per-key idempotency.

    Retrying a confirmation with the same key returns the previously stored
    sequence number and the current view without applying the event again, so a
    duplicate confirmation never re-zones shifts a second time.
    """

    def __init__(self, config):
        self.config = config
        self.state = initial_state(config)
        self.events = []
        self.keys = {}

    def register(self, event, key=None):
        if key is not None and key in self.keys:
            return self.state, self.keys[key], False
        if repeats(self.state, event):
            return self.state, None, False
        self.state = apply_event(self.config, self.state, event)
        seq = len(self.events) + 1
        self.events.append({"seq": seq, **event})
        if key is not None:
            self.keys[key] = seq
        return self.state, seq, True

    def view(self):
        return view(self.config, self.state)


def view(config, state):
    """The read-back contract: live schedule, zones, probabilities and gap."""
    plan = state["plan"]
    stalls = {stall["id"]: stall for stall in config["stalls"]}
    return {
        "zone_assignment": [
            {
                "shift_id": shift["id"],
                "zone": plan["assignments"][shift["id"]],
                "initial_zone": shift["zone"],
                "start": int(shift["start"]),
                "end": int(shift["end"]),
                "work_minutes": int(shift["end"]) - int(shift["start"]),
                "started": shift["id"] in state["started"],
                "moved": plan["assignments"][shift["id"]] != shift["zone"],
            }
            for shift in config["shifts"]
        ],
        "staffing_probability": plan["probability"],
        "threshold": plan["threshold"],
        "retained_original": plan["retained"],
        "best_probability": plan["best_probability"],
        "zone_probabilities": plan["zone_probabilities"],
        "gap": plan["gap"],
        "total_work_minutes": plan["total_shift_minutes"],
        "probability_method": plan["probability_method"],
        "search_method": plan["search_method"],
        "sample_draws": plan["sample_draws"],
        "sample_seed": plan["sample_seed"],
        "pending_stalls": [
            {"id": stall_id, "zone": stalls[stall_id]["zone"],
             "standby_probability": state["probabilities"][stall_id]}
            for stall_id in state["pending"]
        ],
        "confirmed_stalls": [
            {"id": stall_id, "zone": stalls[stall_id]["zone"], "needs_standby": int(value)}
            for stall_id, value in state["resolved"].items()
        ],
        "events_applied": state["events_applied"],
    }
