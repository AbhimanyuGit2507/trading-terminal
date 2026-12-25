"""DhanHQ error classification (https://docs.dhanhq.co -> Annexure: Trading API / Data API errors)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.core.security import redact_secrets

# Token or client ID itself is bad.
TOKEN_INVALID_CODES = frozenset({"DH-901", "807", "808", "809", "810"})
# Token is fine, but the account has no (paid) Data API plan. On trading endpoints DH-902 means
# "no Trading API access" instead, so callers must say which kind of endpoint answered.
NO_API_ACCESS_CODES = frozenset({"DH-902", "806"})
# Slow down and retry.
RATE_LIMIT_CODES = frozenset({"DH-904", "805", "RL001"})

DATA_PLAN_MESSAGE = (
    "Your Dhan token is valid, but this account has no active Data API subscription, so Dhan is "
    "refusing live prices. Subscribe at web.dhan.co -> Profile -> Trading & Data APIs."
)
DATA_REFUSED_MESSAGE = (
    "Your Dhan token is valid, but Dhan is refusing market data right now. "
    "The app retries automatically every few minutes."
)


@dataclass(frozen=True, slots=True)
class DhanErrorInfo:
    code: str | None
    message: str


def _clean_code(raw: Any) -> str | None:
    code = str(raw or "").strip().upper()
    return code or None


def parse_dhan_error(resp: httpx.Response) -> DhanErrorInfo:
    """Read Dhan's error code from either documented body shape."""
    try:
        body = resp.json()
    except ValueError:
        return DhanErrorInfo(None, redact_secrets(resp.text[:250]))
    if not isinstance(body, dict):
        return DhanErrorInfo(None, redact_secrets(resp.text[:250]))

    code = _clean_code(body.get("errorCode"))
    message = str(body.get("errorMessage") or "")
    data = body.get("data")
    if code is None and isinstance(data, dict):
        for key, val in data.items():
            if str(key).isdigit():
                code, message = str(key), str(val)
                break
    return DhanErrorInfo(code, redact_secrets(message or resp.text[:250]))
