"""Input that makes no sense gets an explanation, never "server error"."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError, OperationalError

from app.core.bad_input import BAD_INPUT, is_bad_input
from app.main import app
from app.schemas.domain import DhanTokenSaveRequest


@pytest.mark.parametrize("path", ["/market/expiries?symbol=NIFTY", "/market/chain?symbol=NIFTY"])
def test_a_date_beyond_the_calendar(path: str) -> None:
    answer = TestClient(app).get(f"/api/v1{path}&as_of=9999-12-31T23:59:59Z")
    assert (answer.status_code, answer.json()["detail"]) == (422, BAD_INPUT)


def test_a_value_the_database_refuses_is_not_a_broken_database() -> None:
    refused, gone = Exception("too big"), Exception("connection lost")
    refused.sqlstate = "22003"  # type: ignore[attr-defined]
    gone.sqlstate = "08006"  # type: ignore[attr-defined]
    assert is_bad_input(DBAPIError("INSERT", {}, refused))
    assert not is_bad_input(OperationalError("SELECT", {}, gone))
    assert not is_bad_input(RuntimeError("a fault of our own"))


def test_a_login_copied_from_a_chat_is_cleaned() -> None:
    login = DhanTokenSaveRequest(client_id=" 1000000001\u200b", access_token="\u201ceyJhbGci.eyJ\n zdWIi.sig\u201d\n")
    assert (login.client_id, login.access_token) == ("1000000001", "eyJhbGci.eyJzdWIi.sig")
    with pytest.raises(ValidationError, match="not part of a Dhan login"):
        DhanTokenSaveRequest(client_id="1000000001", access_token="eyJhbGci\u0915.sig")


def test_no_made_up_volatility_when_a_price_holds_no_time_value() -> None:
    from datetime import date

    from app.core.calendar import get_instrument_spec
    from app.quant.option_rows import SideQuote, option_row

    expiry = date(2026, 12, 29)
    spec, t = get_instrument_spec("NIFTY", expiry), 1 / 365
    both = option_row(spec, "NIFTY", expiry, 25600, SideQuote(ltp=400.0), SideQuote(ltp=3.0), 26000.0, t)
    assert both.ce_iv == both.pe_iv > 5
    alone = option_row(spec, "NIFTY", expiry, 25600, SideQuote(ltp=400.0), None, 26000.0, t)
    assert (alone.ce_iv, alone.pe_iv) == (0.0, 0.0)
    assert alone.ce_delta == pytest.approx(1.0)
