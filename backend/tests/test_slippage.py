from __future__ import annotations

from app.services.slippage import slip_pct, together


def _slip(**more: float) -> dict[str, dict[str, float]]:
    return {"slip": {"price": 100.0, "spot": 26000.0, "delta": 0.5, "spot_done": 26010.0, **more}}


def test_the_move_of_the_index_is_not_slippage() -> None:
    assert slip_pct(_slip(), "BUY", 105.0) == 0.0  # 10 points × 0.5
    assert slip_pct(_slip(), "BUY", 106.0) == 1.0
    assert slip_pct(_slip(), "SELL", 106.0) == -1.0  # sold for more than it was worth


def test_unknown_stays_unknown() -> None:
    assert slip_pct(None, "BUY", 10) is None and slip_pct({"slip": {"price": None}}, "BUY", 10) is None
    assert slip_pct(_slip(), "BUY", None) is None
    assert slip_pct({"slip": {"price": 100.0}}, "SELL", 99.0) == 1.0  # without the index: the plain difference


def test_a_strategy_is_weighted_by_money() -> None:
    assert together([(1.0, 9000), (11.0, -1000), (None, 50000)]) == 2.0
    assert together([(None, 5)]) is None
