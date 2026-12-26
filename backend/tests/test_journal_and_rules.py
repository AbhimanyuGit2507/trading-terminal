"""Trades from fills, what habits cost, and the trader's own rules."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app.core.calendar import IST, get_instrument_spec
from app.schemas.domain import DisciplineRules
from app.services import journal
from app.services.discipline import NewTrade, broken_rules, replay, split_change
from app.services.trades import Fill, Trade, build_trades

DAY = date(2026, 12, 21)  # a Monday
EXPIRY = date(2026, 12, 29)
LOT = get_instrument_spec("NIFTY", EXPIRY).lot_size
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=IST)


def _id(strike: int, kind: str = "CE", expiry: date = EXPIRY) -> str:
    return f"NSE_FNO:NIFTY:{expiry.isoformat()}:{strike}:{kind}"


def _at(clock: str, day: date = DAY) -> datetime:
    return datetime.fromisoformat(f"{day}T{clock}:00").replace(tzinfo=IST)


def _fill(cid: str, side: str, price: float, clock: str, lots: float = 1, day: date = DAY) -> Fill:
    return Fill(cid, side, round(lots * LOT), price, _at(clock, day), charges=0.0)  # type: ignore[arg-type]


def _round(clock: str, out: str, made: float, lots: int = 1, day: date = DAY, strike: int = 25000) -> list[Fill]:
    """Buy one call and sell it `made` points higher."""
    return [_fill(_id(strike), "BUY", 100, clock, lots, day), _fill(_id(strike), "SELL", 100 + made, out, lots, day)]


def _trades(*fills: list[Fill]) -> list[Trade]:
    return build_trades([f for group in fills for f in group], {}, NOW)


# ------------------------------------------------------------------- trades


def test_legs_opened_together_are_one_trade_with_one_result() -> None:
    trades = _trades(
        [
            _fill(_id(25500), "SELL", 100, "10:00"),
            _fill(_id(25700), "BUY", 40, "10:01"),
            _fill(_id(25500), "BUY", 130, "11:00"),
            _fill(_id(25700), "SELL", 80, "11:01"),
        ]
    )
    assert len(trades) == 1
    assert trades[0].status == "CLOSED" and trades[0].net == pytest.approx(10 * LOT)
    assert trades[0].closed_at == _at("11:01")


def test_partial_exits_averages_and_reversals() -> None:
    cid = _id(25000)
    trades = _trades(
        [
            _fill(cid, "BUY", 100, "10:00", 2),
            _fill(cid, "SELL", 110, "10:30", 1),
            _fill(cid, "SELL", 90, "11:00", 3),  # closes 1 lot and opens 2 short
            _fill(cid, "BUY", 80, "12:00", 2),
        ]
    )
    assert [t.net for t in trades] == [pytest.approx(0), pytest.approx(20 * LOT)]
    assert trades[1].legs[0].side == "SELL" and trades[1].legs[0].quantity == 2 * LOT


def test_held_to_expiry_uses_the_index_close_or_admits_it_does_not_know() -> None:
    gone = date(2026, 12, 22)
    fills = [Fill(_id(25000, "CE", gone), "SELL", LOT, 50.0, _at("10:00"), charges=0.0)]
    settled = build_trades(fills, {("NIFTY", gone): 25020.0}, NOW)[0]
    assert settled.status == "CLOSED" and settled.net == pytest.approx(30 * LOT)
    unknown = build_trades(fills, {}, NOW)[0]
    assert unknown.status == "UNKNOWN"
    summary = journal.summarise([unknown])
    assert summary.trades == 0 and summary.unknown_trades == 1 and summary.net == 0


def test_charges_are_estimated_only_when_the_broker_did_not_send_them() -> None:
    cid = _id(25000)
    known = build_trades(
        [Fill(cid, "BUY", LOT, 100, _at("10:00"), 25.0), Fill(cid, "SELL", LOT, 100, _at("11:00"), 40.0)], {}, NOW
    )[0]
    assert known.charges == 65.0
    guessed = build_trades([Fill(cid, "BUY", LOT, 100, _at("10:00")), Fill(cid, "SELL", LOT, 100, _at("11:00"))], {}, NOW)[0]
    assert 45 < guessed.charges < 80


# ------------------------------------------------------------------- habits


def test_habits_are_priced_from_the_trades_that_show_them() -> None:
    trades = _trades(
        _round("09:30", "10:00", -10),
        _round("10:05", "10:20", -20),  # five minutes after a loss
        _round("10:30", "11:00", -30),  # ten minutes after a loss, and after two of them
        _round("13:00", "13:30", 40),  # after three losses, two hours later
    )
    habits, tags = journal.find_habits(trades)
    by_key = {h.key: h for h in habits}
    assert by_key["quick_after_loss"].trades == 2
    assert by_key["quick_after_loss"].net == pytest.approx(-50 * LOT)
    assert by_key["after_two_losses"].trades == 2
    assert by_key["too_many"].trades == 1 and by_key["too_many"].net == pytest.approx(40 * LOT)
    assert not by_key["quick_after_loss"].enough  # two trades prove nothing
    assert tags[0] == [] and "quick_after_loss" in tags[1]
    assert "added_to_loser" not in by_key


def test_adding_to_a_loser_is_seen_but_a_filled_in_parts_order_is_not() -> None:
    cid = _id(25000)
    added = _trades([_fill(cid, "BUY", 100, "10:00"), _fill(cid, "BUY", 80, "10:30"), _fill(cid, "SELL", 70, "11:00", 2)])
    assert [h.key for h in journal.find_habits(added)[0]] == ["added_to_loser"]
    parts = _trades([_fill(cid, "BUY", 100, "10:00"), _fill(cid, "BUY", 99, "10:00"), _fill(cid, "SELL", 70, "11:00", 2)])
    assert journal.find_habits(parts)[0] == []


# -------------------------------------------------------------------- rules


def _new(clock: str = "11:00", lots: int = 1, legs: tuple[tuple[str, str, int], ...] | None = None) -> NewTrade:
    return NewTrade(_at(clock), "NIFTY", lots, legs or ((_id(25000), "BUY", lots * LOT),))


def _rules(**kw: object) -> DisciplineRules:
    return DisciplineRules(enabled=True, **kw)  # type: ignore[arg-type]


LOST_TWICE = _round("09:30", "10:00", -10) + _round("10:20", "10:50", -10)


@pytest.mark.parametrize(
    ("rules", "new", "blocked"),
    [
        ({"max_trades_per_day": 2}, _new(), True),
        ({"max_trades_per_day": 3}, _new(), False),
        ({"max_losses_per_day": 2}, _new(), True),
        ({"stop_after_loss_inr": 20 * LOT}, _new(), True),
        ({"stop_after_loss_inr": 20 * LOT + 1}, _new(), False),
        ({"pause_after_loss_min": 30}, _new("11:19"), True),
        ({"pause_after_loss_min": 30}, _new("11:20"), False),
        ({"no_entry_before": "09:30"}, _new("09:29"), True),
        ({"no_entry_after": "15:00"}, _new("15:00"), True),
        ({"no_entry_after": "15:00"}, _new("14:59"), False),
        ({"no_uncovered_sells": True}, _new(legs=((_id(25500), "SELL", LOT),)), True),
        ({"no_uncovered_sells": True}, _new(legs=((_id(25500), "SELL", LOT), (_id(25700), "BUY", LOT))), False),
        ({"no_uncovered_sells": True}, _new(legs=((_id(25500), "SELL", LOT), (_id(25300, "PE"), "BUY", LOT))), True),
        ({"no_expiry_day": True}, _new(legs=((_id(25000, "CE", DAY), "BUY", LOT),)), True),
    ],
)
def test_each_rule(rules: dict[str, object], new: NewTrade, blocked: bool) -> None:
    history = build_trades(LOST_TWICE, {}, _at("11:00"))
    assert bool(broken_rules(_rules(**rules), history, new)) is blocked
    off = DisciplineRules(enabled=False, **rules)  # type: ignore[arg-type]
    assert broken_rules(off, history, new) == []


def test_yesterdays_losses_do_not_count_today() -> None:
    history = build_trades(LOST_TWICE, {}, NOW)
    tomorrow = NewTrade(_at("10:00", date(2026, 12, 22)), "NIFTY", 1, ((_id(25000), "BUY", LOT),))
    assert broken_rules(_rules(max_losses_per_day=1, pause_after_loss_min=375), history, tomorrow) == []


def test_buying_cover_for_an_open_short_is_never_blocked() -> None:
    history = build_trades([*LOST_TWICE, _fill(_id(25500), "SELL", 100, "10:55")], {}, _at("11:00"))
    strict = _rules(max_trades_per_day=1, max_losses_per_day=1, no_entry_after="10:00")
    cover = _new("11:30", legs=((_id(25700), "BUY", LOT),))
    assert broken_rules(strict, history, cover) == []
    more_than_cover = _new("11:30", 2, ((_id(25700), "BUY", 2 * LOT),))
    wrong_type = _new("11:30", legs=((_id(25300, "PE"), "BUY", LOT),))
    dies_first = _new("11:30", legs=((_id(25700, "CE", date(2026, 12, 22)), "BUY", LOT),))
    for other in (more_than_cover, wrong_type, dies_first):
        assert broken_rules(strict, history, other)


def test_bigger_after_a_loss_compares_with_usual_size() -> None:
    usual = [f for i in range(6) for f in _round("10:00", "10:30", 5, day=date(2026, 12, 14) + timedelta(days=i % 5), strike=24000 + 100 * i)]
    history = build_trades(usual + _round("09:30", "10:00", -10), {}, _at("11:00"))
    rules = _rules(no_bigger_after_loss=True)
    assert broken_rules(rules, history, _new(lots=2)) and not broken_rules(rules, history, _new(lots=1))


def test_stricter_now_looser_tomorrow() -> None:
    now = _rules(max_trades_per_day=3, no_entry_after="14:00", no_uncovered_sells=True, pause_after_loss_min=30)
    tighter = now.model_copy(update={"max_trades_per_day": 2, "pause_after_loss_min": 60})
    assert split_change(now, tighter) == (tighter, False)
    mixed = now.model_copy(update={"max_trades_per_day": 2, "no_entry_after": None, "no_uncovered_sells": False})
    today, waits = split_change(now, mixed)
    assert waits and today.max_trades_per_day == 2
    assert today.no_entry_after == "14:00" and today.no_uncovered_sells
    switched_off, waits = split_change(now, now.model_copy(update={"enabled": False}))
    assert waits and switched_off == now


def test_replay_does_not_count_blocked_trades_or_know_the_future() -> None:
    trades = _trades(
        _round("09:30", "10:00", -10),
        _round("10:05", "10:10", -20),  # blocked: within the pause
        _round("10:35", "11:00", 30),  # allowed: the pause runs from 10:00, not from the blocked trade
    )
    kept, blocked = replay(_rules(pause_after_loss_min=30), trades)
    assert [t.net for t in blocked] == [pytest.approx(-20 * LOT)] and len(kept) == 2
    # The first trade is still open when the second starts, so its loss is not known yet.
    overlapping = _trades(_round("09:30", "12:00", -10), _round("10:00", "11:00", 5, strike=25100))
    assert replay(_rules(max_losses_per_day=1), overlapping)[1] == []
    result = journal.replay_rules(DisciplineRules(pause_after_loss_min=30), trades)
    assert result.net_as_traded == pytest.approx(0) and result.net_with_rules == pytest.approx(20 * LOT)


def test_a_quick_new_trade_after_a_loss_is_counted_on_its_own() -> None:
    """Three losses within two minutes are three losses, or the limit on losses comes too late."""
    lost = [f for n in range(3) for f in (
        Fill(_id(25000), "BUY", LOT, 100, _at("10:00") + timedelta(seconds=30 * n), charges=0.0),
        Fill(_id(25000), "SELL", LOT, 90, _at("10:00") + timedelta(seconds=30 * n + 20), charges=0.0),
    )]
    assert [t.net for t in build_trades(lost, {}, NOW)] == [-650.0] * 3
