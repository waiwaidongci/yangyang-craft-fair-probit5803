"""The demo market day is deterministic and exercises both operator paths."""
from src.domain import market, scheduling
from src.domain.fixture import market_day
from src.schemas.market import MarketDayInput
from src.services.market import prepare


def _view():
    config, checksum = prepare(MarketDayInput.model_validate(market_day()))
    return config, checksum, market.view(config, market.initial_state(config))


def test_demo_day_is_deterministic():
    _, first, _ = _view()
    _, second, _ = _view()
    assert first == second


def test_demo_day_clears_the_gate():
    _, _, view = _view()
    assert view["retained_original"] is False
    assert view["staffing_probability"] >= scheduling.SUCCESS_THRESHOLD


def test_demo_day_relocates_some_unstarted_shifts():
    _, _, view = _view()
    moved = [row for row in view["zone_assignment"] if row["moved"]]
    assert moved, "The optimised demo should reassign at least one shift."
    assert all(not row["started"] for row in moved)


def test_demo_day_conserves_labour():
    config, _, view = _view()
    expected = sum(shift["end"] - shift["start"] for shift in config["shifts"])
    assert view["total_work_minutes"] == expected


def test_demo_day_starts_with_no_confirmations():
    _, _, view = _view()
    assert view["confirmed_stalls"] == []
    assert view["pending_stalls"]
