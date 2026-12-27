"""What the parts of the Intraday page's server side share."""

from __future__ import annotations

from datetime import UTC, datetime

from app.core.security import redact_secrets


class IntradayError(ValueError):
    """The request can't be carried out; the text is for the user."""


def aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def reason_of(exc: BaseException) -> str:
    return redact_secrets(str(exc)) or exc.__class__.__name__
