"""Telegram settings over HTTP: read status, save, reset, send a test.

The bot token is accepted here and never returned. Saving a token validates it
against Telegram first, so a typo is refused rather than stored. Nothing on this
router can place, close or resize an order: it configures a messaging channel.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from app.telegram.client import TelegramAPIError, get_updates, send_message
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


@router.get("/chats")
def telegram_chats() -> dict[str, Any]:
    """Chats that have messaged this bot — the ids it is allowed to answer.

    A bot cannot open a conversation. Until the operator presses **Start** in the
    bot, ``sendMessage`` answers ``Bad Request: chat not found`` — which the
    console could only report as ``TELEGRAM_API_REFUSED``, indistinguishable from a
    typo in the id. This reads the ids from Telegram's own update queue, so the
    number is copied rather than guessed.

    Read-only, and the same one-purpose read the account-linking flow already
    uses: a received message can never place, close, resize or configure anything.
    """

    token = (
        telegram_settings.config.telegram_bot_token.get_secret_value()
        or telegram_settings.config.verification_bot_token
    )
    if not token:
        return {
            "chats": [],
            "code": "TELEGRAM_TOKEN_MISSING",
            "message": "Save a bot token first, then press Start in the bot.",
        }
    try:
        updates = get_updates(token, limit=100)
    except TelegramAPIError as exc:
        return {
            "chats": [],
            "code": exc.code,
            "message": str(exc),
            "note": (
                "Telegram refused the read. A webhook set on this bot blocks "
                "getUpdates; delete it with deleteWebhook, or use a different bot."
            ),
        }

    seen: dict[str, dict[str, Any]] = {}
    for item in updates:
        message = (
            item.get("message")
            or item.get("edited_message")
            or item.get("channel_post")
            or {}
        )
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if chat_id is None:
            continue
        seen[str(chat_id)] = {
            "id": str(chat_id),
            "type": str(chat.get("type") or ""),
            "name": str(
                chat.get("username")
                or chat.get("title")
                or chat.get("first_name")
                or ""
            ),
        }
    return {
        "chats": list(seen.values()),
        "count": len(seen),
        "note": (
            "Only chats that have messaged the bot. Press Start in the bot from the "
            "phone that should receive alerts, then read this again."
        ),
    }


@router.post("/test")
def test_telegram() -> dict[str, Any]:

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
            "hint": _chat_hint(str(exc)),
            "orders_sent": 0,
        }
    return {
        "delivered": True,
        "code": "",
        "message": "Test message delivered.",
        "hint": "",
        "orders_sent": 0,
    }


def _chat_hint(message: str) -> str:
    """Turn Telegram's refusal into the action that fixes it.

    Three failures account for almost every "test not delivered", and all of them
    arrive as the same ``TELEGRAM_API_REFUSED``. Telegram already says which one it
    is; the console used to discard the sentence and show only the code.
    """

    text = (message or "").lower()
    if "can't send messages to the bot" in text or "can't send messages to itself" in text:
        return (
            "That id is the bot's own id — the digits before the colon in its token. "
            "Use your own chat id: open the bot, press Start, then Detect chat id."
        )
    if "chat not found" in text:
        return (
            "Telegram has no chat with that id for this bot. Press Start in the bot "
            "from that account first, then Detect chat id."
        )
    if "bot can't initiate conversation" in text or "bot was blocked" in text:
        return "That account has never started (or has blocked) the bot. Press Start, or unblock it."
    if "unauthorized" in text:
        return "Telegram rejected the bot token. Rotate it with @BotFather and save the new one."
    return ""
