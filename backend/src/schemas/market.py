"""Request validation for a market-day staffing run."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.domain.scheduling import (
    MAX_DRAWS,
    MAX_HORIZON_MINUTES,
    MAX_UNLOAD_MINUTES,
    MIN_DRAWS,
)


class StallInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    zone: str = Field(min_length=1, max_length=32)
    unload_start: int = Field(ge=0, le=MAX_HORIZON_MINUTES)
    unload_minutes: int = Field(ge=0, le=MAX_UNLOAD_MINUTES)
    confirmation_age_days: float = Field(ge=0, le=45)
    past_occupancy: float = Field(ge=0, le=1)


class ShiftInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    zone: str = Field(min_length=1, max_length=32)
    start: int = Field(ge=0, le=MAX_HORIZON_MINUTES)
    end: int = Field(gt=0, le=MAX_HORIZON_MINUTES)


class HistoryRow(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    confirmation_age_days: float = Field(ge=0, le=45)
    past_occupancy: float = Field(ge=0, le=1)
    unload_minutes: float = Field(ge=0, le=150)
    needs_standby: int = Field(ge=0, le=1)
    observed: int = Field(1, ge=0, le=1)


class SampleParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sample_draws: int = Field(8192, ge=MIN_DRAWS, le=MAX_DRAWS)
    sample_seed: int = Field(760, ge=0, le=2**31 - 1)


class MarketDayInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=3, max_length=120, pattern=r"^[^/\\]+$")
    zones: list[str] = Field(min_length=1, max_length=40)
    history: list[HistoryRow] = Field(min_length=1, max_length=5000)
    stalls: list[StallInput] = Field(min_length=1, max_length=2000)
    shifts: list[ShiftInput] = Field(min_length=1, max_length=2000)
    parameters: SampleParameters = SampleParameters()


class EventInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    kind: Literal["confirmation", "shift_start"]
    stall_id: str | None = Field(None, min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    shift_id: str | None = Field(None, min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    needs_standby: int | None = Field(None, ge=0, le=1)

    def describe(self) -> dict:
        if self.kind == "confirmation":
            if self.stall_id is None or self.needs_standby is None:
                raise ValueError("A confirmation requires stall_id and needs_standby.")
            if self.shift_id is not None:
                raise ValueError("A confirmation must not include shift_id.")
            return {"kind": "confirmation", "stall_id": self.stall_id, "needs_standby": self.needs_standby}
        if self.shift_id is None:
            raise ValueError("A shift start requires shift_id.")
        if self.stall_id is not None or self.needs_standby is not None:
            raise ValueError("A shift start must not include stall_id or needs_standby.")
        return {"kind": "shift_start", "shift_id": self.shift_id}
