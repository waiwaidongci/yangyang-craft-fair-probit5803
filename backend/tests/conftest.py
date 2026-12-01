"""Shared fixtures: a deterministic same-venue history and a small market day."""
import pytest

from src.domain.fixture import sample_rows


@pytest.fixture(scope="session")
def history():
    return [row for row in sample_rows() if row["observed"]]


def stall(identifier, zone, start, minutes, age=8.0, occupancy=0.5):
    return {"id": identifier, "zone": zone, "unload_start": start, "unload_minutes": minutes,
            "confirmation_age_days": age, "past_occupancy": occupancy}


def shift(identifier, zone, start, end):
    return {"id": identifier, "zone": zone, "start": start, "end": end}


@pytest.fixture
def market_config(history):
    return {
        "zones": ["A", "B"],
        "history": history,
        "stalls": [
            stall("st-1", "A", 0, 40, age=4.0, occupancy=0.4),
            stall("st-2", "A", 20, 50, age=9.0, occupancy=0.3),
            stall("st-3", "B", 0, 40, age=3.0, occupancy=0.2),
            stall("st-4", "B", 30, 60, age=12.0, occupancy=0.6),
        ],
        "shifts": [
            shift("sh-1", "A", 0, 120),
            shift("sh-2", "B", 0, 120),
            shift("sh-3", "A", 60, 180),
            shift("sh-4", "B", 60, 180),
        ],
        "parameters": {"sample_draws": 8192, "sample_seed": 760},
    }
