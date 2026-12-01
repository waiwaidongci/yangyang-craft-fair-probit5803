"""Create a market day, register confirmations and shift starts, read it back."""
import hashlib
import json

from src.database import pool
from src.domain import market
from src.errors import Problem
from src.models import audit, market as model


def _config(data):
    return {
        "zones": list(data.zones),
        "history": [row.model_dump() for row in data.history],
        "stalls": [row.model_dump() for row in data.stalls],
        "shifts": [row.model_dump() for row in data.shifts],
        "parameters": data.parameters.model_dump(),
    }


def _checksum(config):
    return hashlib.sha256(
        json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
    ).hexdigest()


def _invalid(error):
    return Problem(422, "invalid_market_day", str(error))


def prepare(data):
    config = _config(data)
    try:
        market.validate_plan(config)
    except ValueError as error:
        raise _invalid(error) from None
    return config, _checksum(config)


def create(data, actor_id):
    config, checksum = prepare(data)
    try:
        state = market.initial_state(config)
    except ValueError as error:
        raise _invalid(error) from None
    with pool.connection() as conn:
        item, created = model.insert(conn, data.name, config, checksum, state, actor_id)
        if item["config_sha256"] != checksum:
            raise Problem(409, "market_day_conflict", "That name already identifies a different market day.")
        if created:
            audit.record(conn, actor_id, "market_day.planned", item["id"], {"checksum": checksum})
    return _summary(item, market.view(config, state))


def _summary(item, view):
    return {
        "id": item["id"],
        "name": item["name"],
        "config_sha256": item["config_sha256"],
        "created_at": item["created_at"],
        "updated_at": item["updated_at"],
        "staffing_probability": view["staffing_probability"],
        "retained_original": view["retained_original"],
        "total_work_minutes": view["total_work_minutes"],
        "zone_count": len(view["zone_probabilities"]),
        "pending_stall_count": len(view["pending_stalls"]),
    }


def list_days(limit, offset):
    with pool.connection() as conn:
        rows = model.latest(conn, limit, offset)
        result = []
        for row in rows:
            record = model.retrieve(conn, row["id"])
            result.append(_summary(row, market.view(record["config"], record["state"])))
    return result


def detail(market_day_id):
    with pool.connection() as conn:
        record = model.retrieve(conn, market_day_id)
        if record is None:
            raise Problem(404, "market_day_missing", "Market day was not found.")
        events = model.events(conn, market_day_id)
    view = market.view(record["config"], record["state"])
    return {
        **_summary(record, view),
        **view,
        "events": [
            {"seq": row["seq"], "kind": row["kind"], **row["payload"], "created_at": row["created_at"]}
            for row in events
        ],
    }


def _apply(record, event):
    try:
        return market.apply_event(record["config"], record["state"], event)
    except ValueError as error:
        raise _invalid(error) from None


def register(market_day_id, event, key, actor_id):
    """Advance one market day by one event, deduplicating on the idempotency key.

    The row is locked so two late confirmations that race are applied in
    registration order; the sequence number is allocated inside the lock. A
    retried key (or a repeat of an already-recorded outcome) returns the current
    state without applying the event again.
    """
    with pool.connection() as conn:
        record = model.retrieve(conn, market_day_id, lock=True)
        if record is None:
            raise Problem(404, "market_day_missing", "Market day was not found.")
        history = model.events(conn, market_day_id)
        if key is not None and any(row["idempotency_key"] == key for row in history):
            return _noop(conn, market_day_id, key)
        if market.repeats(record["state"], event):
            return _noop(conn, market_day_id, key)
        next_seq = len(history) + 1
        new_state = _apply(record, event)
        model.append_event(conn, market_day_id, next_seq, event["kind"], event, key, actor_id)
        model.save_state(conn, market_day_id, new_state)
        audit.record(conn, actor_id, f"market_day.{event['kind']}", market_day_id, {"seq": next_seq})
        record = model.retrieve(conn, market_day_id)
    view = market.view(record["config"], new_state)
    return {**_summary(record, view), **view, "seq": next_seq, "applied": True}


def _noop(conn, market_day_id, key):
    record = model.retrieve(conn, market_day_id)
    view = market.view(record["config"], record["state"])
    seq = model.seq_for_key(conn, market_day_id, key) if key is not None else None
    return {**_summary(record, view), **view, "seq": seq, "applied": False}
