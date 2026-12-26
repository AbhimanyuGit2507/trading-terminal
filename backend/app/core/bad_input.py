"""Tells a request that makes no sense apart from a fault of the server."""

from __future__ import annotations

from sqlalchemy.exc import DBAPIError

BAD_INPUT = "A number or date in this request is out of range, or the text holds a character that can't be saved."


def is_bad_input(exc: BaseException) -> bool:
    if isinstance(exc, DBAPIError):
        # 22xxx: the database works, but the value doesn't fit. asyncpg refuses some by itself, without a code.
        code = str(getattr(exc.orig, "sqlstate", None) or "")
        return code.startswith("22") or type(exc.orig.__cause__).__name__ == "DataError" if exc.orig else False
    return isinstance(exc, OverflowError)
