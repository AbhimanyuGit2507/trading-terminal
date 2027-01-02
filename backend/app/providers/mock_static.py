"""Deterministic analytical Black-76 MarketDataProvider (unit tests & parity CLI)."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime

import numpy as np

from app.core.calendar import (
    IST,
    ExpiryInfo,
    InstrumentSpec,
    get_expiries,
    get_instrument_spec,
    round_to_tick,
    time_to_expiry_years,
    to_ist,
)
from app.core.contracts import parse_contract_id
from app.quant.black76 import greeks_black76_scalar
from app.quant.mock_chain import (
    DEFAULT_SPOTS,
    DEFAULT_VIX,
    MockChainData,
    generate_mock_option_chain,
    svi_skew_iv,
)
from app.schemas.domain import (
    LegQuoteSchema,
    OptionChainRowSchema,
    Symbol,
    WsTickFrameSchema,
)


class MockStaticProvider:
    """Zero-RNG deterministic MarketDataProvider for tests & theoretical Black-76 verification."""

    def __init__(self, deterministic: bool = True) -> None:
        self.deterministic = deterministic

    async def get_instrument_spec(
        self, symbol: str, as_of: datetime | date | None = None
    ) -> InstrumentSpec:
        return get_instrument_spec(symbol, as_of)

    async def get_expiries(
        self, symbol: str, as_of: datetime | None = None, count: int = 8
    ) -> list[ExpiryInfo]:
        now_ist = to_ist(as_of) if as_of is not None else datetime.now(IST)
        return get_expiries(symbol, now_ist, count=count)

    async def get_option_chain(
        self, symbol: str, expiry: date | None = None, as_of: datetime | None = None
    ) -> tuple[MockChainData, list[ExpiryInfo]]:
        from app.services.market_schedule import resolve_effective_as_of

        now_ist, _ = resolve_effective_as_of(as_of)
        expiries = get_expiries(symbol, now_ist)
        if not expiries:
            raise ValueError(f"No active expiries found for {symbol}")
        chosen_expiry = expiry or expiries[0].expiry_date
        sym = symbol.upper()
        chain = generate_mock_option_chain(
            symbol=sym,
            expiry=chosen_expiry,
            as_of=now_ist,
            spot_override=DEFAULT_SPOTS[sym],
            vix_override=DEFAULT_VIX,
        )
        return chain, expiries

    async def get_contract_quotes(
        self, contract_ids: list[str], as_of: datetime | None = None
    ) -> dict[str, LegQuoteSchema]:
        """Batch-fetch quotes across multiple expiries/symbols for activeLegQuotes."""
        from app.services.market_schedule import resolve_effective_as_of

        now_ist, _ = resolve_effective_as_of(as_of)
        grouped: dict[tuple[str, date], list[tuple[str, str, float | None]]] = defaultdict(list)

        for cid in contract_ids:
            parsed = parse_contract_id(cid)
            if parsed.kind == "SPOT" or parsed.expiry is None:
                continue
            grouped[(parsed.symbol, parsed.expiry)].append((cid, parsed.kind, parsed.strike))

        quotes: dict[str, LegQuoteSchema] = {}
        for (sym, exp_date), items in grouped.items():
            chain, _ = await self.get_option_chain(sym, expiry=exp_date, as_of=now_ist)
            by_strike = {row.strike: row for row in chain.rows}
            spec = get_instrument_spec(sym, exp_date)
            t_years = max(time_to_expiry_years(now_ist, exp_date), 1.0 / (365.0 * 24.0))

            for cid, kind, strike in items:
                if kind == "FUT":
                    spread = max(
                        spec.tick_size, round_to_tick(chain.futures_price * 0.0002, spec.tick_size)
                    )
                    quotes[cid] = LegQuoteSchema(
                        contract_id=cid,
                        expiry=exp_date,
                        strike=None,
                        option_type="FUT",
                        ltp=chain.futures_price,
                        bid=round(chain.futures_price - spread, 2),
                        ask=round(chain.futures_price + spread, 2),
                        iv=0.0,
                        delta=1.0,
                        gamma=0.0,
                        theta=0.0,
                        vega=0.0,
                        forward_price=chain.forward_price,
                        updated_at=now_ist,
                    )
                    continue

                assert strike is not None
                row = by_strike.get(float(strike))
                if row is not None:
                    is_ce = kind == "CE"
                    quotes[cid] = LegQuoteSchema(
                        contract_id=cid,
                        expiry=exp_date,
                        strike=row.strike,
                        option_type="CE" if is_ce else "PE",
                        ltp=row.ce_ltp if is_ce else row.pe_ltp,
                        bid=row.ce_bid if is_ce else row.pe_bid,
                        ask=row.ce_ask if is_ce else row.pe_ask,
                        iv=row.ce_iv if is_ce else row.pe_iv,
                        delta=row.ce_delta if is_ce else row.pe_delta,
                        gamma=row.ce_gamma if is_ce else row.pe_gamma,
                        theta=row.ce_theta if is_ce else row.pe_theta,
                        vega=row.ce_vega if is_ce else row.pe_vega,
                        forward_price=chain.forward_price,
                        updated_at=now_ist,
                    )
                else:
                    term_adj = 1.0 + 0.04 * math.exp(-t_years * 52.0)
                    atm_iv = (chain.india_vix / 100.0) * term_adj
                    iv_val = float(
                        svi_skew_iv(
                            np.array([strike], dtype=np.float64),
                            chain.forward_price,
                            atm_iv,
                            t_years,
                        )[0]
                    )
                    g = greeks_black76_scalar(
                        forward=chain.forward_price,
                        strike=strike,
                        t_years=t_years,
                        sigma=iv_val,
                        option_type="CE" if kind == "CE" else "PE",
                        r=0.0,
                    )
                    ltp = round_to_tick(g.price, spec.tick_size)
                    spread = max(spec.tick_size, round_to_tick(ltp * 0.004, spec.tick_size))
                    quotes[cid] = LegQuoteSchema(
                        contract_id=cid,
                        expiry=exp_date,
                        strike=strike,
                        option_type="CE" if kind == "CE" else "PE",
                        ltp=ltp,
                        bid=max(spec.tick_size, round(ltp - spread, 2)),
                        ask=round(ltp + spread, 2),
                        iv=round(iv_val * 100.0, 2),
                        delta=round(g.delta, 4),
                        gamma=round(g.gamma, 6),
                        theta=round(g.theta, 2),
                        vega=round(g.vega, 2),
                        forward_price=chain.forward_price,
                        updated_at=now_ist,
                    )
        return quotes

    def keep_streaming(self, contract_ids: set[str]) -> None:
        """Every price is always available here."""

    def spot_now(self, symbol: str) -> float | None:
        return None

    def sizes(self, contract_id: str) -> tuple[int, int] | None:
        return None

    def is_streamed(self, contract_ids: list[str]) -> bool:
        return True

    async def build_tick_frame(
        self,
        symbol: Symbol,
        chain_expiry: date | None,
        active_contracts: list[str],
        as_of: datetime | None = None,
    ) -> WsTickFrameSchema:
        from app.services.market_schedule import resolve_effective_as_of

        now_ist, _ = resolve_effective_as_of(as_of)
        chain, _ = await self.get_option_chain(symbol, expiry=chain_expiry, as_of=now_ist)
        leg_quotes = (
            await self.get_contract_quotes(active_contracts, as_of=now_ist)
            if active_contracts
            else {}
        )
        return WsTickFrameSchema(
            type="tick",
            symbol=symbol,
            chain_expiry=chain.expiry,
            as_of=chain.as_of,
            spot=chain.spot,
            futures_price=chain.futures_price,
            forward_price=chain.forward_price,
            india_vix=chain.india_vix,
            atm_strike=chain.atm_strike,
            chain_deltas=[
                OptionChainRowSchema.model_validate(r, from_attributes=True)
                for r in chain.rows
            ],
            leg_quotes=leg_quotes,
        )
