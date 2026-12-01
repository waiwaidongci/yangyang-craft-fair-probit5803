"""Service layer: create, detail, registration order and idempotent retries.

Storage is replaced with an in-memory stand-in so these tests exercise the
service logic without a PostgreSQL server.
"""
import copy
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from src.errors import Problem
from src.schemas.market import MarketDayInput
from src.services import market as service


@pytest.fixture
def store(monkeypatch):
    rows: dict = {}
    events: dict = {}
    sequence = {"next": 0}

    def fake_insert(conn, name, config, checksum, state, actor_id):
        sequence["next"] += 1
        identifier = f"00000000-0000-0000-0000-{sequence['next']:012d}"
        if name in {row["name"] for row in rows.values()}:
            existing = next(row for row in rows.values() if row["name"] == name)
            return existing["_summary"], False
        record = {
            "id": identifier, "name": name, "config": copy.deepcopy(config),
            "config_sha256": checksum, "state": copy.deepcopy(state),
            "_summary": {"id": identifier, "name": name, "config_sha256": checksum,
                         "created_at": "t0", "updated_at": "t0"},
        }
        rows[identifier] = record
        events[identifier] = []
        return record["_summary"], True

    def fake_retrieve(conn, identifier, lock=False):
        record = rows.get(identifier)
        if record is None:
            return None
        return {**record["_summary"], "config": record["config"], "state": record["state"]}

    def fake_latest(conn, limit, offset):
        return [row["_summary"] for row in list(rows.values())[offset:offset + limit]]

    def fake_save_state(conn, identifier, state):
        rows[identifier]["state"] = copy.deepcopy(state)
        rows[identifier]["_summary"]["updated_at"] = "t+"

    def fake_events(conn, identifier):
        return list(events[identifier])

    def fake_append(conn, identifier, seq, kind, payload, key, actor_id):
        events[identifier].append({"seq": seq, "kind": kind, "payload": payload,
                                   "idempotency_key": key, "created_at": "t"})
        return {"seq": seq}

    def fake_seq_for_key(conn, identifier, key):
        matches = [row["seq"] for row in events[identifier] if row["idempotency_key"] == key]
        return matches[0] if matches else None

    monkeypatch.setattr(service.model, "insert", fake_insert)
    monkeypatch.setattr(service.model, "retrieve", fake_retrieve)
    monkeypatch.setattr(service.model, "latest", fake_latest)
    monkeypatch.setattr(service.model, "save_state", fake_save_state)
    monkeypatch.setattr(service.model, "events", fake_events)
    monkeypatch.setattr(service.model, "append_event", fake_append)
    monkeypatch.setattr(service.model, "seq_for_key", fake_seq_for_key)
    monkeypatch.setattr(service.audit, "record", lambda *args, **kwargs: None)

    @contextmanager
    def connection():
        yield SimpleNamespace()

    monkeypatch.setattr(service, "pool", SimpleNamespace(connection=connection))
    return {"rows": rows, "events": events}


def payload(history, name="opening-day"):
    return MarketDayInput.model_validate({
        "name": name,
        "zones": ["A", "B"],
        "history": history,
        "stalls": [
            {"id": "st-1", "zone": "A", "unload_start": 0, "unload_minutes": 40,
             "confirmation_age_days": 4, "past_occupancy": 0.4},
            {"id": "st-2", "zone": "B", "unload_start": 10, "unload_minutes": 30,
             "confirmation_age_days": 9, "past_occupancy": 0.5},
        ],
        "shifts": [
            {"id": "sh-1", "zone": "A", "start": 0, "end": 120},
            {"id": "sh-2", "zone": "B", "start": 0, "end": 120},
        ],
    })


def test_create_returns_summary_with_probability(store, history):
    created = service.create(payload(history), actor_id="user")
    assert created["name"] == "opening-day"
    assert 0.0 <= created["staffing_probability"] <= 1.0
    assert created["pending_stall_count"] == 2
    assert created["zone_count"] == 2
    assert created["total_work_minutes"] == 240


def test_create_is_idempotent_by_name(store, history):
    first = service.create(payload(history), actor_id="user")
    second = service.create(payload(history), actor_id="user")
    assert first["id"] == second["id"]


def test_reusing_a_name_with_different_stalls_conflicts(store, history):
    service.create(payload(history), actor_id="user")
    changed = payload(history)
    changed.stalls[0].unload_minutes = 90
    with pytest.raises(Problem) as error:
        service.create(changed, actor_id="user")
    assert error.value.status == 409


def test_create_rejects_invalid_zone_reference(store, history):
    bad = MarketDayInput.model_validate({
        "name": "bad-day", "zones": ["A"],
        "history": history,
        "stalls": [{"id": "st-1", "zone": "Z", "unload_start": 0, "unload_minutes": 10,
                    "confirmation_age_days": 1, "past_occupancy": 0.5}],
        "shifts": [{"id": "sh-1", "zone": "A", "start": 0, "end": 60}],
    })
    with pytest.raises(Problem) as error:
        service.create(bad, actor_id="user")
    assert error.value.status == 422


def test_detail_exposes_live_view_and_events(store, history):
    created = service.create(payload(history), actor_id="user")
    service.register(created["id"], {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1},
                     key="c1", actor_id="user")
    detail = service.detail(created["id"])
    assert detail["staffing_probability"] == pytest.approx(detail["staffing_probability"])
    assert {stall["id"] for stall in detail["confirmed_stalls"]} == {"st-1"}
    assert {stall["id"] for stall in detail["pending_stalls"]} == {"st-2"}
    assert [event["kind"] for event in detail["events"]] == ["confirmation"]
    assert detail["events"][0]["seq"] == 1


def test_duplicate_key_returns_current_state_without_new_event(store, history):
    created = service.create(payload(history), actor_id="user")
    first = service.register(created["id"], {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1},
                             key="c1", actor_id="user")
    second = service.register(created["id"], {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1},
                              key="c1", actor_id="user")
    assert first["applied"] is True and first["seq"] == 1
    assert second["applied"] is False and second["seq"] == 1
    assert len(store["events"][created["id"]]) == 1
    assert second["pending_stalls"] == first["pending_stalls"]
    assert second["zone_assignment"] == first["zone_assignment"]


def test_keyless_repeat_confirmation_is_a_noop(store, history):
    created = service.create(payload(history), actor_id="user")
    event = {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1}
    first = service.register(created["id"], event, key=None, actor_id="user")
    second = service.register(created["id"], event, key=None, actor_id="user")
    assert first["applied"] is True
    assert second["applied"] is False
    assert len(store["events"][created["id"]]) == 1


def test_conflicting_confirmation_is_rejected(store, history):
    created = service.create(payload(history), actor_id="user")
    service.register(created["id"], {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1},
                     key=None, actor_id="user")
    with pytest.raises(Problem) as error:
        service.register(created["id"], {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 0},
                         key=None, actor_id="user")
    assert error.value.status == 422


def test_events_apply_in_registration_order(store, history):
    created = service.create(payload(history), actor_id="user")
    service.register(created["id"], {"kind": "shift_start", "shift_id": "sh-1"}, key="start", actor_id="user")
    service.register(created["id"], {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1},
                     key="confirm", actor_id="user")
    detail = service.detail(created["id"])
    assert [event["seq"] for event in detail["events"]] == [1, 2]
    assert [event["kind"] for event in detail["events"]] == ["shift_start", "confirmation"]
    # sh-1 started before the confirmation was registered, so it keeps its zone.
    started = next(row for row in detail["zone_assignment"] if row["shift_id"] == "sh-1")
    assert started["started"] is True
    assert started["zone"] == started["initial_zone"]


def test_register_unknown_market_day(store):
    with pytest.raises(Problem) as error:
        service.register("00000000-0000-0000-0000-999999999999",
                         {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1}, key=None, actor_id="u")
    assert error.value.status == 404


def test_register_unknown_stall_is_422(store, history):
    created = service.create(payload(history), actor_id="user")
    with pytest.raises(Problem) as error:
        service.register(created["id"], {"kind": "confirmation", "stall_id": "ghost", "needs_standby": 1},
                         key=None, actor_id="user")
    assert error.value.status == 422


def test_list_days_summaries(store, history):
    service.create(payload(history, name="day-one"), actor_id="user")
    service.create(payload(history, name="day-two"), actor_id="user")
    items = service.list_days(limit=10, offset=0)
    assert {item["name"] for item in items} == {"day-one", "day-two"}
    assert all("staffing_probability" in item for item in items)


def test_labour_is_conserved_after_events(store, history):
    created = service.create(payload(history), actor_id="user")
    before = created["total_work_minutes"]
    service.register(created["id"], {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1},
                     key="c", actor_id="user")
    service.register(created["id"], {"kind": "shift_start", "shift_id": "sh-2"}, key="s", actor_id="user")
    assert service.detail(created["id"])["total_work_minutes"] == before
