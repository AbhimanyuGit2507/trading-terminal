"""Color-highlighted, subsystem-tagged logging setup for local & production observability."""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

_RESET = "\033[0m"
_DIM = "\033[2m"
_BOLD = "\033[1m"
_RED = "\033[31m"
_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_BLUE = "\033[34m"
_MAGENTA = "\033[35m"
_CYAN = "\033[36m"

_LEVEL_COLORS: dict[int, str] = {
    logging.DEBUG: _DIM + _CYAN,
    logging.INFO: _GREEN,
    logging.WARNING: _YELLOW,
    logging.ERROR: _BOLD + _RED,
    logging.CRITICAL: _BOLD + _RED,
}


def _tag_for_logger(name: str) -> tuple[str, str]:
    if name.startswith("app.ui"):
        return "UI-EVENT", _MAGENTA
    if name.startswith("app.api.ws"):
        return "WS", _CYAN
    if "risk_guard" in name or name.endswith(".risk"):
        return "RISK", _YELLOW
    if "dhan" in name:
        return "DHAN", _BLUE
    if "http" in name or name == "app.access":
        return "API", _GREEN
    if name.startswith("uvicorn"):
        return "UVICORN", _BLUE
    if name.startswith("sqlalchemy"):
        return "SQL", _DIM + _CYAN
    return "BACKEND", _BLUE


class HighlightedFormatter(logging.Formatter):
    """Formats terminal logs with IST timestamps, colorized levels, and subsystem tags."""

    def __init__(self, use_color: bool = True) -> None:
        super().__init__()
        self._use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=IST).strftime("%H:%M:%S.%f")[:-3]
        tag, tag_color = _tag_for_logger(record.name)
        lvl = record.levelname[:5].ljust(5)
        msg = record.getMessage()

        if record.exc_info:
            msg = f"{msg}\n{self.formatException(record.exc_info)}"

        if not self._use_color:
            return f"{ts} [{tag:<8}] {lvl} | {msg}"

        lvl_color = _LEVEL_COLORS.get(record.levelno, _GREEN)
        return (
            f"{_DIM}{ts}{_RESET} "
            f"{tag_color}{_BOLD}[{tag:<8}]{_RESET} "
            f"{lvl_color}{lvl}{_RESET} "
            f"{_DIM}|{_RESET} {msg}"
        )


def configure_logging() -> None:
    """Configure root + app loggers cleanly once."""
    level_name = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    force_color = os.getenv("FORCE_COLOR", "1") == "1"
    use_color = force_color or sys.stdout.isatty()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(HighlightedFormatter(use_color=use_color))

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    for logger_name in ("uvicorn", "uvicorn.error", "app", "app.access", "app.ui"):
        lg = logging.getLogger(logger_name)
        lg.handlers.clear()
        lg.propagate = True
        lg.setLevel(level)

    # These log full request URLs at INFO, which would put the Dhan PIN and TOTP in the logs.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # Silence duplicate raw uvicorn.access lines since our TraceMiddleware logs rich API latency + req_id
    access_lg = logging.getLogger("uvicorn.access")
    access_lg.handlers.clear()
    access_lg.propagate = False
    access_lg.setLevel(logging.WARNING)

