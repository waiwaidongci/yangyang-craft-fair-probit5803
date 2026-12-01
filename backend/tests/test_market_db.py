"""Live PostgreSQL checks for the market-day ledger.

Skipped unless a database is reachable at DATABASE_URL. Run from the host with a
reachable server (for example the Compose database on 127.0.0.1:17779):

    DATABASE_URL=postgresql://lab:<password>@127.0.0.1:17779/lab python -m pytest tests/test_market_db.py
"""
import uuid

import pytest
import psycopg

from src.config import settings


def _available() -> bool:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=1):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _available(), reason="PostgreSQL is not reachable")


@pytest.fixture(scope="module", autouse=True)
def schema():
    from src.database import migrate, pool
    pool.open(wait=True)
    migrate()
    yield
    pool.close()


@pytest.fixture
def account():
    from src.database import pool
    identifier = uuid.uuid4()
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO users(id,username,role,password_hash) VALUES (%s,%s,'analyst','x')",
            (identifier, f"analyst-{identifier.hex[:8]}"),
        )
    return str(identifier)


def _payload(name, history):
    return {
        "name": name, "zones": ["A", "B"], "history": history,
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
    }


def test_double_submit_replays_without_duplicate_event(account, history):
    from src.database import pool
    from src.schemas.market import MarketDayInput
    from src.services import market as service

    name = f"day-{uuid.uuid4().hex[:8]}"
    created = service.create(MarketDayInput.model_validate(_payload(name, history)), account)
    event = {"kind": "confirmation", "stall_id": "st-1", "needs_standby": 1}
    first = service.register(created["id"], event, key="same-key", actor_id=account)
    second = service.register(created["id"], event, key="same-key", actor_id=account)
    assert first["applied"] is True
    assert second["applied"] is False
    resume = service.register(created["id"], event, key="fresh-key", actor_id=account)
    assert resume["applied"] is False  # same outcome, new key: still a no-op
    with pool.connection() as conn:
        count = conn.execute(
            "SELECT count(*) AS n FROM market_events WHERE market_day_id=%s", (created["id"],),
        ).fetchone()["n"]
    assert count == 1


def test_concurrent_registrations_serialize(account, history):
    from concurrent.futures import ThreadPoolExecutor

    from src.schemas.market import MarketDayInput
    from src.services import market as service

    name = f"day-{uuid.uuid4().hex[:8]}"
    created = service.create(MarketDayInput.model_validate(_payload(name, history)), account)

    def send(index):
        try:
            return service.register(
                created["id"], {"kind": "confirmation", "stall_id": "st-2", "needs_standby": index},
                key=f"key-{index}", actor_id=account,
            )
        except Exception as error:  # conflicting outcome under the lock
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(send, [0, 1]))
    applied = [r for r in results if isinstance(r, dict) and r["applied"]]
    # st-2 can only be confirmed once; exactly one outcome wins the lock.
    assert len(applied) == 1
    state = service.detail(created["id"])
    assert {stall["id"] for stall in state["confirmed_stalls"]} == {"st-2"}
    assert len(state["events"]) == 1
