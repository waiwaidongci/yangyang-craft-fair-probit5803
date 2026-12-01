"""HTTP contract: roles, validation and idempotency headers for market days."""
import pytest
from fastapi.testclient import TestClient

from src.app import app
from src.principal import current_user
from src.services import market as service


DAY = "9acb8922-b3ee-4a03-a82a-189c7b8619e1"


@pytest.fixture
def client(monkeypatch):
    def fake_user(role="analyst"):
        return {"id": "u-1", "username": role, "role": role}

    app.dependency_overrides[current_user] = lambda: fake_user()

    store = {"created": None, "events": []}

    def fake_create(data, actor_id):
        store["created"] = data
        return {"id": DAY, "name": data.name, "staffing_probability": 0.93,
                "retained_original": False, "total_work_minutes": 240, "zone_count": 2, "pending_stall_count": 2}

    def fake_detail(identifier):
        return {"id": str(identifier), "staffing_probability": 0.93, "pending_stalls": []}

    def fake_register(identifier, event, key, actor_id):
        store["events"].append((event, key))
        return {"id": str(identifier), "seq": len(store["events"]), "applied": True, **event}

    monkeypatch.setattr(service, "create", fake_create)
    monkeypatch.setattr(service, "detail", fake_detail)
    monkeypatch.setattr(service, "register", fake_register)
    monkeypatch.setattr(service, "list_days", lambda limit, offset: [])
    monkeypatch.setattr("src.routes.market.write_allowed", lambda *args, **kwargs: True)
    yield TestClient(app), store
    app.dependency_overrides.clear()


def body(history):
    return {
        "name": "opening-day", "zones": ["A", "B"], "history": history,
        "stalls": [{"id": "st-1", "zone": "A", "unload_start": 0, "unload_minutes": 40,
                    "confirmation_age_days": 3, "past_occupancy": 0.4}],
        "shifts": [{"id": "sh-1", "zone": "A", "start": 0, "end": 120}],
    }


def test_create_market_day(client, history):
    http, _ = client
    response = http.post("/api/market-days", json=body(history))
    assert response.status_code == 201
    assert response.json()["id"] == DAY


def test_create_requires_analyst(client, history):
    http, _ = client
    app.dependency_overrides[current_user] = lambda: {"id": "r", "username": "reader", "role": "reader"}
    response = http.post("/api/market-days", json=body(history))
    assert response.status_code == 403


def test_create_rejects_bad_body(client, history):
    http, _ = client
    payload = body(history)
    payload["stalls"][0]["unload_start"] = -5
    response = http.post("/api/market-days", json=payload)
    assert response.status_code == 422


def test_event_requires_analyst(client):
    http, _ = client
    app.dependency_overrides[current_user] = lambda: {"id": "r", "username": "reader", "role": "reader"}
    response = http.post(f"/api/market-days/{DAY}/events",
                         json={"kind": "shift_start", "shift_id": "sh-1"})
    assert response.status_code == 403


def test_event_confirmation_contract(client):
    http, store = client
    response = http.post(
        f"/api/market-days/{DAY}/events",
        json={"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1},
        headers={"Idempotency-Key": "confirm-1"},
    )
    assert response.status_code == 200
    assert store["events"] == [({"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1}, "confirm-1")]


def test_event_rejects_missing_fields(client):
    http, _ = client
    response = http.post(f"/api/market-days/{DAY}/events", json={"kind": "confirmation", "stall_id": "st-1"})
    assert response.status_code == 422


def test_shift_start_event_contract(client):
    http, store = client
    response = http.post(f"/api/market-days/{DAY}/events", json={"kind": "shift_start", "shift_id": "sh-1"})
    assert response.status_code == 200
    assert store["events"][0][0] == {"kind": "shift_start", "shift_id": "sh-1"}


def test_read_back(client):
    http, _ = client
    response = http.get(f"/api/market-days/{DAY}")
    assert response.status_code == 200
    assert response.json()["staffing_probability"] == 0.93


def test_list(client):
    http, _ = client
    assert http.get("/api/market-days").json() == []
