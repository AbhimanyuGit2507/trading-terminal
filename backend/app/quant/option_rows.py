"""Option chain rows from real prices. A side nobody quoted stays at 0, which means "no price"."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from app.core.calendar import InstrumentSpec
from app.core.contracts import build_option_contract_id, parse_contract_id
from app.quant.black76 import (
    SIGMA_FLOOR,
    compute_synthetic_forward,
    greeks_black76_scalar,
    implied_volatility_black76,
)
from app.quant.mock_chain import MockChainData, MockOptionRow
from app.schemas.domain import LegQuoteSchema

Side = Literal["CE", "PE"]


@dataclass(frozen=True, slots=True)
class SideQuote:
    """One option's own market data. Zero bid, ask or iv means it was not given."""

    ltp: float
    bid: float = 0.0
    ask: float = 0.0
    iv: float = 0.0  # as a fraction
    oi: int = 0
    oi_change: int = 0
    greeks: Mapping[str, float] | None = None  # as sent by Dhan


def forward_from_prices(
    calls: Mapping[float, float], puts: Mapping[float, float]
) -> tuple[float, float] | None:
    """(synthetic future, its strike) from strikes priced on both sides, or None without any."""
    both = sorted(k for k, px in calls.items() if px > 0 and puts.get(k, 0.0) > 0)
    if not both:
        return None
    return compute_synthetic_forward(
        strikes=both, call_ltps=[calls[k] for k in both], put_ltps=[puts[k] for k in both], spot_fallback=0.0
    )


def _own_iv(quote: SideQuote | None, opt: Side, strike: float, forward: float, t_years: float) -> float:
    """Implied volatility as a fraction, or 0 when the price holds no time value to work it out from."""
    if quote is None or quote.ltp <= 0:
        return 0.0
    iv = quote.iv
    if iv <= SIGMA_FLOOR and t_years > 0:
        iv = implied_volatility_black76(quote.ltp, forward, strike, t_years, opt, r=0.0)
    return iv if iv > SIGMA_FLOOR else 0.0


def _side_fields(
    prefix: str, quote: SideQuote | None, opt: Side, strike: float, forward: float, t_years: float, iv: float
) -> dict[str, float | int]:
    if quote is None or quote.ltp <= 0:
        # Open interest is a fact of its own: it may be known where no price is.
        fields: dict[str, float | int] = dict.fromkeys(
            ("ltp", "bid", "ask", "iv", "delta", "gamma", "theta", "vega"), 0.0
        )
        fields["oi"] = quote.oi if quote else 0
        fields["oi_change"] = quote.oi_change if quote else 0
    else:
        calc = greeks_black76_scalar(forward, strike, t_years, iv, opt, r=0.0)
        sent = quote.greeks or {}
        fields = {
            "ltp": round(quote.ltp, 2),
            "bid": round(quote.bid, 2),
            "ask": round(quote.ask, 2),
            "iv": round(iv * 100.0, 2),
            "delta": round(float(sent.get("delta") or calc.delta), 4),
            "gamma": round(float(sent.get("gamma") or calc.gamma), 6),
            "theta": round(float(sent.get("theta") or calc.theta), 2),
            "vega": round(float(sent.get("vega") or calc.vega), 2),
            "oi": quote.oi,
            "oi_change": quote.oi_change,
        }
    return {f"{prefix}_{name}": value for name, value in fields.items()}


def option_row(
    spec: InstrumentSpec,
    symbol: str,
    expiry: date,
    strike: float,
    call: SideQuote | None,
    put: SideQuote | None,
    forward: float,
    t_years: float,
) -> MockOptionRow:
    """`forward` is only used to work out implied volatility and Greeks from the real prices."""
    call_iv = _own_iv(call, "CE", strike, forward, t_years)
    put_iv = _own_iv(put, "PE", strike, forward, t_years)
    # A call and a put of one strike share their volatility. Deep in the money the price is all
    # intrinsic value, and only the other side can tell.
    call_iv, put_iv = call_iv or put_iv, put_iv or call_iv
    return MockOptionRow(
        strike=strike,
        ce_contract_id=build_option_contract_id(spec.exchange, symbol, expiry, strike, "CE"),
        pe_contract_id=build_option_contract_id(spec.exchange, symbol, expiry, strike, "PE"),
        **_side_fields("ce", call, "CE", strike, forward, t_years, call_iv),  # type: ignore[arg-type]
        **_side_fields("pe", put, "PE", strike, forward, t_years, put_iv),  # type: ignore[arg-type]
    )


def chain_quotes(
    chain: MockChainData, contract_ids: Iterable[str], updated_at: datetime, is_live: bool = False
) -> dict[str, LegQuoteSchema]:
    """Quotes of the asked options that have a price on this chain."""
    rows = {row.strike: row for row in chain.rows}
    quotes: dict[str, LegQuoteSchema] = {}
    for cid in contract_ids:
        parsed = parse_contract_id(cid)
        row = rows.get(parsed.strike) if parsed.strike is not None else None
        if row is None or parsed.kind not in ("CE", "PE"):
            continue
        side = parsed.kind.lower()
        fields = {
            name: getattr(row, f"{side}_{name}")
            for name in ("ltp", "bid", "ask", "iv", "delta", "gamma", "theta", "vega")
        }
        if fields["ltp"] <= 0:
            continue
        quotes[cid] = LegQuoteSchema(
            contract_id=cid,
            expiry=chain.expiry,
            strike=row.strike,
            option_type=parsed.kind,
            forward_price=chain.forward_price,
            updated_at=updated_at,
            is_live=is_live,
            **fields,
        )
    return quotes
