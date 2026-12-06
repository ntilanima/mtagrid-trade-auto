"""Minimal Telegram Bot API calls used by the operator settings.

Outbound only: these functions send a message and read bot metadata. They cannot
open a position, close one, resize one or change configuration, and they have no
webhook or polling loop.
"""

from __future__ import annotations

import logging

import httpx

__all__ = ["TelegramAPIError", "get_me", "get_updates", "send_message"]

logger = logging.getLogger(__name__)


class TelegramAPIError(RuntimeError):
    """Telegram refused the request, or could not be reached."""

    def __init__(self, message: str, *, code: str = "TELEGRAM_ERROR", status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _post(token: str, method: str, payload: dict | None = None, *, timeout: float = 5.0):
    if not token:
        raise TelegramAPIError("no bot token is configured", code="TELEGRAM_TOKEN_MISSING")
    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        response = httpx.post(url, json=payload or {}, timeout=timeout)
    except Exception as exc:  # network failure is a refusal, never a crash
        raise TelegramAPIError("Telegram could not be reached", code="TELEGRAM_UNREACHABLE") from exc
    try:
        body = response.json()
    except Exception:
        body = {}
    if response.status_code >= 300 or not body.get("ok", False):
        description = str(body.get("description") or f"HTTP {response.status_code}")
        raise TelegramAPIError(description, code="TELEGRAM_API_REFUSED", status=response.status_code)
    return body.get("result")


def get_me(token: str, *, timeout: float = 5.0) -> dict:
    """Return the bot's own profile; used to validate a token before it is saved."""

    return dict(_post(token, "getMe", timeout=timeout) or {})


def send_message(token: str, chat_id: str, text: str, *, timeout: float = 5.0) -> bool:
    """Send one plain-text message. Returns ``True`` or raises ``TelegramAPIError``."""

    if not chat_id:
        raise TelegramAPIError("no chat id is configured", code="TELEGRAM_CHAT_MISSING")
    _post(
        token,
        "sendMessage",
        {
            "chat_id": str(chat_id),
            "text": text,
            "disable_web_page_preview": True,
        },
        timeout=timeout,
    )
    return True

def get_updates(token: str, *, limit: int = 100, timeout: float = 5.0) -> list[dict]:
    """Read pending updates.

    Used for **one** thing: spotting the ``/start <token>`` that links a chat to
    an account. It is not a command channel: a received message cannot place,
    close or resize an order, change a setting or release a switch. The caller
    serialises these calls because Telegram refuses concurrent long polls.
    """

    result = _post(
        token, "getUpdates", {"limit": max(1, int(limit))}, timeout=timeout
    )
    return list(result or [])
