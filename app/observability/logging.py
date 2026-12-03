"""Structured logging with mandatory secret redaction.

Every log record passes through :class:`RedactionFilter`, which removes
token-like values.  Credentials must never appear in logs, request traces or
error reports; this is a defence in depth, not a replacement for keeping
secrets out of code in the first place.

Each request carries a correlation id (``X-Request-ID``): it is stored in a
context variable here, emitted with every structured record, and returned to
the caller, so one HTTP call can be followed through the market-data, risk,
strategy and broker layers.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

_SENSITIVE_PAIR = re.compile(
    r"(?i)\b(access_token|refresh_token|token|secret|client_secret|password|passwd|"
    r"api[_-]?key|authorization|bearer)\b(\s*[=:]\s*|\s+)([^\s,;\"'}&]+)"
)
_BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+")

REDACTED = "***REDACTED***"

#: Correlation id of the request being handled (``"-"`` outside a request).
request_id_var: ContextVar[str] = ContextVar("mtaagrid_request_id", default="-")

#: Structured fields every JSON record may carry.
STRUCTURED_FIELDS = (
    "event",
    "symbol",
    "timeframe",
    "path",
    "method",
    "status_code",
    "duration_ms",
    "broker",
    "mode",
    "client_order_id",
    "position_id",
    "code",
    "reason",
    "count",
)


def get_request_id() -> str:
    return request_id_var.get()


def set_request_id(value: str) -> None:
    request_id_var.set(value or "-")


def scrub_text(value: str) -> str:
    """Remove credential-like fragments from a string."""

    text = _BEARER.sub("Bearer " + REDACTED, value)
    return _SENSITIVE_PAIR.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)


class RedactionFilter(logging.Filter):
    """Scrub secrets from messages and arguments before they are emitted."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: D102
        # Render first, then scrub the final text.  This catches secrets passed
        # as format arguments and avoids leaving placeholders without args.
        try:
            rendered = record.getMessage()
        except Exception:  # pragma: no cover - malformed record
            rendered = str(record.msg)
        record.msg = scrub_text(rendered)
        record.args = ()
        record.request_id = get_request_id()
        return True


class JsonFormatter(logging.Formatter):
    """Minimal structured formatter (no external dependency)."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_text(record.getMessage()),
            "request_id": getattr(record, "request_id", get_request_id()),
        }
        for key in STRUCTURED_FIELDS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = scrub_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


class TextFormatter(logging.Formatter):
    """Human-readable formatter that still carries the correlation id."""

    def format(self, record: logging.LogRecord) -> str:
        record.request_id = getattr(record, "request_id", get_request_id())
        rendered = super().format(record)
        return scrub_text(rendered)


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    message: str,
    **fields: Any,
) -> None:
    """Emit one structured event (``extra`` keys never clobber ``record``).

    Callers pass business fields only; secrets are scrubbed by the filter even
    if one is passed by mistake.
    """

    extra = {"event": event}
    for key, value in fields.items():
        if value is not None:
            extra[key] = value
    if level >= logging.ERROR:
        logger.error(message, extra=extra)
    elif level >= logging.WARNING:
        logger.warning(message, extra=extra)
    elif level >= logging.INFO:
        logger.info(message, extra=extra)
    else:
        logger.debug(message, extra=extra)


_configured = False


def configure_logging(level: str = "INFO", json_logs: bool = True) -> None:
    """Configure the root logger once."""

    global _configured
    if _configured:
        return

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        JsonFormatter()
        if json_logs
        else TextFormatter(
            "%(asctime)s %(levelname)-8s [%(request_id)s] %(name)s: %(message)s"
        )
    )
    handler.addFilter(RedactionFilter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    for noisy in ("uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(noisy)
        logger.handlers.clear()
        logger.propagate = True
        logger.setLevel(level.upper())

    _configured = True
