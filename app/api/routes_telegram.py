"""Telegram settings over HTTP: read status, save, reset, send a test.

The bot token is accepted here and never returned. Saving a token validates it
against Telegram first, so a typo is refused rather than stored. Nothing on this
router can place, close or resize an order: it configures a messaging channel.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from app.telegram.client import TelegramAPIError, send_message
from app.telegram.settings import TelegramConfigError, telegram_settings

router = APIRouter(prefix="/api/telegram", tags=["telegram"])

_STATUS = {
    "TELEGRAM_TOKEN_INVALID": 400,
    "TELEGRAM_CHAT_INVALID": 400,
    "TELEGRAM_CONFIG_INVALID": 400,
    "UNKNOWN_SETTING": 400,
    "CREDENTIAL_KEY_MISSING": 503,
    "TELEGRAM_UNREACHABLE": 502,
    "TELEGRAM_API_REFUSED": 400,
    "TELEGRAM_TOKEN_MISSING": 400,
    "TELEGRAM_CHAT_MISSING": 400,
}


def _actor(request: Request) -> str:
    if request.headers.get("x-api-key") or request.headers.get("authorization"):
        return "api-key"
    return "local-operator"


def _http(exc: Exception, code: str) -> HTTPException:
    return HTTPException(
        status_code=_STATUS.get(code, 400),
        detail={"code": code, "message": str(exc)},
    )


@router.get("")
def read_telegram() -> dict[str, Any]:
    """Current channel status. The token is masked, never returned."""

    return telegram_settings.effective()


@router.put("")
def update_telegram(
    request: Request, payload: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    """Save the provided fields. Unknown keys are refused, not ignored.

    An explicitly empty ``bot_token`` or ``verification_token`` clears the stored
    value; an omitted field is left unchanged.
    """

    try:
        return telegram_settings.save(payload, actor=_actor(request))
    except TelegramConfigError as exc:
        raise _http(exc, exc.code) from exc
    except TelegramAPIError as exc:
        raise _http(exc, exc.code) from exc


@router.delete("")
def reset_telegram(request: Request) -> dict[str, Any]:
    """Forget console overrides and fall back to the deployment values."""

    return telegram_settings.reset(actor=_actor(request))


@router.post("/test")
def test_telegram() -> dict[str, Any]:
    """Send one plain message to the notification chat. It cannot trade."""

    #: The test proves the *message* channel. Verification is per-user, so it is
    #: proved by registering an account, not by a test to the operator's chat.
    token = (
        telegram_settings.config.telegram_bot_token.get_secret_value()
        or telegram_settings.config.verification_bot_token
    )
    chat = telegram_settings.config.telegram_chat_id
    if not token or not chat:
        return {
            "delivered": False,
            "code": "TELEGRAM_NOT_CONFIGURED",
            "message": "Set a bot token and a chat id first.",
            "orders_sent": 0,
        }
    try:
        send_message(
            token,
            chat,
            "[MtaaGrid Auto] Telegram settings test. No trading action was taken.",
        )
    except TelegramAPIError as exc:
        return {
            "delivered": False,
            "code": exc.code,
            "message": str(exc),
            "orders_sent": 0,
        }
    return {
        "delivered": True,
        "code": "",
        "message": "Test message delivered.",
        "orders_sent": 0,
    }
