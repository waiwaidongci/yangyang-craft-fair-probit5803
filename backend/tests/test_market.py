"""Ordering, re-estimation, idempotency and read-back for a market day."""
import pytest

from src.domain import market


def _confirm(stall_id, needs):
    return {"kind": "confirmation", "stall_id": stall_id, "needs_standby": needs}


def _start(shift_id):
    return {"kind": "shift_start", "shift_id": shift_id}


def test_initial_plan_has_every_stall_pending(market_config):
    state = market.initial_state(market_config)
    assert state["pending"] == [stall["id"] for stall in market_config["stalls"]]
    assert set(state["probabilities"]) == set(state["pending"])
    assert all(0.0 <= value <= 1.0 for value in state["probabilities"].values())


def test_confirming_a_stall_removes_it_from_pending(market_config):
    ledger = market.Ledger(market_config)
    state, seq, applied = ledger.register(_confirm("st-2", 1), key="st-2")
    assert applied and seq == 1
    assert "st-2" not in state["pending"]
    assert state["resolved"] == {"st-2": 1}
    # A confirmed need is a certainty, not an estimate.
    assert state["probabilities"]["st-2"] == 1.0


def test_reestimate_changes_remaining_stalls(market_config):
    ledger = market.Ledger(market_config)
    before = dict(ledger.state["probabilities"])
    ledger.register(_confirm("st-2", 1), key="st-2")
    after = ledger.state["probabilities"]
    moved = [key for key in after if key != "st-2" and abs(after[key] - before[key]) > 1e-9]
    assert moved, "Refitting should shift at least one remaining stall's estimate."


def test_confirmed_zero_is_certain_and_does_not_need_a_helper(market_config):
    ledger = market.Ledger(market_config)
    state, _, _ = ledger.register(_confirm("st-1", 0), key="st-1")
    assert state["probabilities"]["st-1"] == 0.0


def test_duplicate_confirmation_key_is_not_reapplied(market_config):
    ledger = market.Ledger(market_config)
    first, seq, applied = ledger.register(_confirm("st-1", 1), key="st-1")
    second, seq_again, applied_again = ledger.register(_confirm("st-1", 1), key="st-1")
    assert applied is True and applied_again is False
    assert seq == seq_again == 1
    assert first == second
    assert len(ledger.events) == 1


def test_repeated_confirmation_without_key_is_a_noop(market_config):
    ledger = market.Ledger(market_config)
    first, seq, applied = ledger.register(_confirm("st-1", 1))
    second, seq_again, applied_again = ledger.register(_confirm("st-1", 1))
    assert applied is True and applied_again is False
    assert seq_again is None
    assert first == second
    assert len(ledger.events) == 1


def test_conflicting_confirmation_without_key_is_rejected(market_config):
    ledger = market.Ledger(market_config)
    ledger.register(_confirm("st-1", 1))
    with pytest.raises(ValueError, match="already confirmed a different outcome"):
        ledger.register(_confirm("st-1", 0))


def test_repeated_shift_start_is_a_noop(market_config):
    ledger = market.Ledger(market_config)
    _, seq, applied = ledger.register(_start("sh-1"))
    _, seq_again, applied_again = ledger.register(_start("sh-1"))
    assert applied is True and applied_again is False
    assert seq == 1 and seq_again is None
    assert len(ledger.events) == 1


def test_unknown_stall_or_shift_is_rejected(market_config):
    ledger = market.Ledger(market_config)
    with pytest.raises(ValueError, match="Unknown stall"):
        ledger.register(_confirm("ghost", 1))
    with pytest.raises(ValueError, match="Unknown shift"):
        ledger.register(_start("ghost"))


def test_shift_start_pins_current_zone(market_config):
    ledger = market.Ledger(market_config)
    zone = ledger.state["assignment"]["sh-1"]
    state, _, _ = ledger.register(_start("sh-1"))
    assert state["started"]["sh-1"] == zone
    assert state["assignment"]["sh-1"] == zone


def test_confirmation_after_start_cannot_move_started_shift(market_config):
    ledger = market.Ledger(market_config)
    ledger.register(_start("sh-1"), key="sh-1-start")
    pinned = ledger.state["assignment"]["sh-1"]
    # A late confirmation that would otherwise pull sh-1 elsewhere must leave it.
    ledger.register(_confirm("st-1", 1), key="st-1")
    moved = ledger.state["assignment"]["sh-1"]
    assert moved == pinned


def test_registration_order_decides_confirmation_before_start(market_config):
    before = market.Ledger(market_config)
    before.register(_confirm("st-2", 1), key="c")
    before.register(_start("sh-1"), key="s")

    after = market.Ledger(market_config)
    after.register(_start("sh-1"), key="s")
    after.register(_confirm("st-2", 1), key="c")

    # Same two events, same order of registration -> identical final state.
    replay = market.replay(market_config, before.events)
    assert replay["assignment"] == before.state["assignment"]
    assert replay["resolved"] == before.state["resolved"]


def test_replay_reproduces_ledger_state(market_config):
    ledger = market.Ledger(market_config)
    ledger.register(_confirm("st-1", 1), key="a")
    ledger.register(_start("sh-2"), key="b")
    ledger.register(_confirm("st-3", 0), key="c")
    rebuilt = market.replay(market_config, ledger.events)
    assert rebuilt["assignment"] == ledger.state["assignment"]
    assert rebuilt["probabilities"] == ledger.state["probabilities"]
    assert rebuilt["pending"] == ledger.state["pending"]


def test_view_reports_live_schedule_and_probabilities(market_config):
    ledger = market.Ledger(market_config)
    ledger.register(_confirm("st-1", 1), key="st-1")
    view = ledger.view()
    assert {"zone_assignment", "staffing_probability", "threshold", "gap",
            "pending_stalls", "confirmed_stalls", "total_work_minutes"} <= set(view)
    assert view["threshold"] == 0.9
    assert all(0.0 <= value <= 1.0 for value in view["zone_probabilities"].values())
    assert {stall["id"] for stall in view["confirmed_stalls"]} == {"st-1"}
    assert {stall["id"] for stall in view["pending_stalls"]} == {"st-2", "st-3", "st-4"}


def test_total_work_minutes_is_conserved_through_events(market_config):
    ledger = market.Ledger(market_config)
    base = ledger.view()["total_work_minutes"]
    ledger.register(_confirm("st-1", 1), key="s1")
    ledger.register(_start("sh-2"), key="s2")
    ledger.register(_confirm("st-4", 1), key="s4")
    assert ledger.view()["total_work_minutes"] == base


def test_retention_keeps_the_last_working_schedule(history):
    # One busy zone with three stalls and a second zone with a spare shift. The
    # initial plan moves the spare shift into the busy zone and clears the gate.
    config = {
        "zones": ["A", "B"],
        "history": history,
        "stalls": [
            {"id": "s1", "zone": "A", "unload_start": 0, "unload_minutes": 60,
             "confirmation_age_days": 5, "past_occupancy": 0.5},
            {"id": "s2", "zone": "A", "unload_start": 0, "unload_minutes": 60,
             "confirmation_age_days": 5, "past_occupancy": 0.5},
            {"id": "s3", "zone": "A", "unload_start": 0, "unload_minutes": 60,
             "confirmation_age_days": 5, "past_occupancy": 0.5},
        ],
        "shifts": [
            {"id": "hA", "zone": "A", "start": 0, "end": 120},
            {"id": "hB", "zone": "B", "start": 0, "end": 120},
        ],
        "parameters": {"sample_draws": 8192, "sample_seed": 760},
    }
    state = market.initial_state(config)
    assert state["assignment"]["hB"] == "A"  # optimiser borrowed B's shift
    assert state["plan"]["retained"] is False

    for stall_id in ("s1", "s2", "s3"):
        state = market.apply_event(config, state, _confirm(stall_id, 1))

    # Three simultaneous needs but only two helpers in A: infeasible. Retain the
    # working (already moved) schedule and report the gap, rather than snapping
    # back to home zones.
    assert state["plan"]["retained"] is True
    assert state["assignment"] == {"hA": "A", "hB": "A"}
    assert state["plan"]["gap"]["worst_zone"] == "A"
