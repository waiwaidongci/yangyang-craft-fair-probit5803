"""Persistence for market-day staffing plans and their event ledger."""

from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = "id, name, config_sha256, created_at, updated_at"


def insert(conn, name, config, checksum, state, actor_id):
    created = conn.execute(
        f"""INSERT INTO market_days(id,name,config,config_sha256,state,created_by)
        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(name) DO NOTHING RETURNING {SUMMARY}""",
        (uuid4(), name, Jsonb(config), checksum, Jsonb(state), actor_id),
    ).fetchone()
    if created:
        return created, True
    return conn.execute(f"SELECT {SUMMARY} FROM market_days WHERE name=%s", (name,)).fetchone(), False


def retrieve(conn, market_day_id, lock=False):
    statement = "SELECT * FROM market_days WHERE id=%s" + (" FOR UPDATE" if lock else "")
    return conn.execute(statement, (market_day_id,)).fetchone()


def latest(conn, limit, offset):
    return conn.execute(
        f"SELECT {SUMMARY} FROM market_days ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def save_state(conn, market_day_id, state):
    conn.execute(
        "UPDATE market_days SET state=%s, updated_at=now() WHERE id=%s",
        (Jsonb(state), market_day_id),
    )


def events(conn, market_day_id):
    return conn.execute(
        "SELECT seq, kind, payload, idempotency_key, created_at FROM market_events "
        "WHERE market_day_id=%s ORDER BY seq",
        (market_day_id,),
    ).fetchall()


def seq_for_key(conn, market_day_id, key):
    row = conn.execute(
        "SELECT seq FROM market_events WHERE market_day_id=%s AND idempotency_key=%s",
        (market_day_id, key),
    ).fetchone()
    return row["seq"] if row else None


def append_event(conn, market_day_id, seq, kind, payload, key, actor_id):
    created = conn.execute(
        """INSERT INTO market_events(market_day_id,seq,kind,payload,idempotency_key,created_by)
        VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT (market_day_id, idempotency_key) DO NOTHING RETURNING seq""",
        (market_day_id, seq, kind, Jsonb(payload), key, actor_id),
    ).fetchone()
    if created:
        return created, True
    return conn.execute(
        "SELECT seq FROM market_events WHERE market_day_id=%s AND idempotency_key=%s",
        (market_day_id, key),
    ).fetchone(), False
