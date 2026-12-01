from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.market import EventInput, MarketDayInput
from src.services import market


router = APIRouter(prefix="/market-days", tags=["Market-day staffing"])


@router.post("", status_code=201)
def create(data: MarketDayInput, user=Depends(require(Role.ANALYST))):
    return market.create(data, user["id"])


@router.get("")
def list_days(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return market.list_days(limit, offset)


@router.get("/{market_day_id}")
def read(market_day_id: UUID, _user=Depends(current_user)):
    return market.detail(market_day_id)


@router.post("/{market_day_id}/events")
def register_event(
    market_day_id: UUID,
    data: EventInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"market:{user['id']}", 60):
        raise Problem(429, "event_limited", "Event quota reached for this minute.")
    try:
        event = data.describe()
    except ValueError as error:
        raise Problem(422, "invalid_event", str(error)) from None
    return market.register(market_day_id, event, key, user["id"])
