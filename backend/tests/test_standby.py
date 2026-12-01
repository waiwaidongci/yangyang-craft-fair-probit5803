"""Standby probability model: fitting, refit on confirmation, guards."""
import numpy as np
import pytest

from src.domain import standby


def test_predict_returns_a_probability_per_pending_stall(history):
    pending = [{"id": f"p{i}", "confirmation_age_days": i, "past_occupancy": 0.5, "unload_minutes": 45}
               for i in range(5)]
    values = standby.predict(history, pending)
    assert set(values) == {row["id"] for row in pending}
    assert all(0.0 <= value <= 1.0 for value in values.values())


def test_more_confirmation_age_raises_standby_probability(history):
    pending = [
        {"id": "young", "confirmation_age_days": 1.0, "past_occupancy": 0.5, "unload_minutes": 45},
        {"id": "old", "confirmation_age_days": 30.0, "past_occupancy": 0.5, "unload_minutes": 45},
    ]
    values = standby.predict(history, pending)
    assert values["old"] > values["young"]


def test_higher_past_occupancy_lowers_standby_probability(history):
    pending = [
        {"id": "busy", "confirmation_age_days": 10.0, "past_occupancy": 0.95, "unload_minutes": 45},
        {"id": "slow", "confirmation_age_days": 10.0, "past_occupancy": 0.05, "unload_minutes": 45},
    ]
    values = standby.predict(history, pending)
    assert values["busy"] < values["slow"]


def test_ignores_unobserved_history_rows(history):
    pending = [{"id": "p", "confirmation_age_days": 5.0, "past_occupancy": 0.5, "unload_minutes": 45}]
    masked = [{**row, "observed": 0} for row in history[:5]]
    base = standby.predict(history, pending)["p"]
    with_masked = standby.predict(history + masked, pending)["p"]
    assert base == pytest.approx(with_masked)


def test_empty_pending_returns_empty(history):
    assert standby.predict(history, []) == {}


def test_insufficient_history_is_rejected():
    with pytest.raises(ValueError, match="completed same-venue records"):
        standby.predict([], [{"id": "p", "confirmation_age_days": 1, "past_occupancy": 0.5, "unload_minutes": 10}])


def test_single_class_history_is_rejected():
    rows = [{"id": f"r{i}", "confirmation_age_days": 5, "past_occupancy": 0.5,
             "unload_minutes": 30, "needs_standby": 1, "observed": 1} for i in range(20)]
    with pytest.raises(ValueError, match="both standby outcomes"):
        standby.predict(rows, [{"id": "p", "confirmation_age_days": 5, "past_occupancy": 0.5, "unload_minutes": 30}])


def test_predicted_probabilities_are_bounded(history):
    rng = np.random.default_rng(3)
    pending = [{"id": f"p{i}", "confirmation_age_days": float(rng.uniform(0, 45)),
                "past_occupancy": float(rng.uniform(0, 1)),
                "unload_minutes": float(rng.uniform(0, 150))} for i in range(40)]
    for value in standby.predict(history, pending).values():
        assert 0.0 <= value <= 1.0
