"""Structured logging with mandatory secret redaction.

Every log record passes through :class:`RedactionFilter`, which removes
token-like values.  Credentials must never appear in logs, request traces or
error reports; this is a defence in depth, not a replacement for keeping
secrets out of code in the first place.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone

_SENSITIVE_PAIR = re.compile(
    r"(?i)\b(access_token|refresh_token|token|secret|client_secret|password|passwd|"
    r"api[_-]?key|authorization|bearer)\b(\s*[=:]\s*|\s+)([^\s,;\"'}&]+)"
)
_BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+")

REDACTED = "***REDACTED***"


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
        return True


class JsonFormatter(logging.Formatter):
    """Minimal structured formatter (no external dependency)."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("symbol", "timeframe", "event", "path", "status_code"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


_configured = False


def configure_logging(level: str = "INFO", json_logs: bool = True) -> None:
    """Configure the root logger once."""

    global _configured
    if _configured:
        return

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if json_logs else logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
    ))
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
