"""Telegram delivery of one-time verification codes.

Design rules, unchanged from the monitoring notifier this borrows from:

* **Outbound only.**  This module sends a code to a chat the user named. It
  cannot receive a reply, has no webhook and no command path, and nothing here
  can place an order, change configuration or release a kill switch.
* **Never throws.**  Delivery is reported as a boolean; an unreachable bot is
  logged at WARNING and the caller decides what to tell the person. A failed
  message must not leave an account in an unknown state.
* **The code is not a log line.**  Only the code *hash* is stored by the auth
  service; this module never logs the message body.
"""

from __future__ import annotations

import logging

import httpx

from app.config import Settings, settings
from app.observability.logging import scrub_text

__all__ = ["TelegramCodeSender"]

logger = logging.getLogger(__name__)


class TelegramCodeSender:
    """Sends a verification code to one chat, or quietly reports failure."""

    def __init__(
        self,
        config: Settings | None = None,
        *,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.config = config or settings
        self._timeout = timeout_seconds

    @property
    def configured(self) -> bool:
        return bool(self.config.verification_bot_token)

    def render(self, code: str, *, purpose: str = "registration") -> str:
        """The exact text that would be sent (kept small and scrubbable)."""

        minutes = max(1, int(self.config.auth_verification_code_ttl_seconds) // 60)
        labels = {
            "registration": "verification",
            "login": "login",
            "password_reset": "password reset",
        }
        label = labels.get(purpose, purpose.replace("_", " "))
        return scrub_text(
            f"[MtaaGrid Auto] Your {label} code is {code}. "
            f"It expires in {minutes} minute(s). Nobody will ever ask you for it. "
            "If you did not request this, ignore this message."
        )

    def send_code(self, chat_id: str, code: str, *, purpose: str = "registration") -> bool:
        """Deliver ``code`` to ``chat_id``.  Returns ``True`` only on success."""

        token = self.config.verification_bot_token
        destination = (chat_id or "").strip()
        if not token or not destination:
            return False
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(
                    url,
                    json={
                        "chat_id": destination,
                        "text": self.render(code, purpose=purpose),
                        "disable_web_page_preview": True,
                    },
                )
        except Exception as exc:  # never propagate: delivery is best effort
            logger.warning(
                "Verification code delivery failed",
                extra={
                    "event": "auth_verification_failed",
                    "reason": type(exc).__name__,
                },
            )
            return False
        if response.status_code >= 300:
            logger.warning(
                "Verification code delivery was refused",
                extra={
                    "event": "auth_verification_failed",
                    "status": response.status_code,
                },
            )
            return False
        return True

    def send_contact_request(self, chat_id: str) -> bool:
        """Ask the chat to share its phone number with a reply-keyboard button.

        Telegram sends the person's own number back as a ``contact`` update only
        when they tap the button, so the number is verified by Telegram rather
        than typed. This is the only inbound message the auth bot reads.
        """

        token = self.config.verification_bot_token
        destination = (chat_id or "").strip()
        if not token or not destination:
            return False
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        text = scrub_text(
            "[MtaaGrid Auto] To finish linking, tap the button below to share "
            "your phone number. It is used only to identify your account."
        )
        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(
                    url,
                    json={
                        "chat_id": destination,
                        "text": text,
                        "reply_markup": {
                            "keyboard": [
                                [
                                    {
                                        "text": "Share phone number",
                                        "request_contact": True,
                                    }
                                ]
                            ],
                            "resize_keyboard": True,
                            "one_time_keyboard": True,
                        },
                    },
                )
        except Exception as exc:  # delivery is best effort
            logger.warning(
                "Contact request failed",
                extra={
                    "event": "auth_contact_request_failed",
                    "reason": type(exc).__name__,
                },
            )
            return False
        if response.status_code >= 300:
            logger.warning(
                "Contact request was refused",
                extra={
                    "event": "auth_contact_request_failed",
                    "status": response.status_code,
                },
            )
            return False
        return True

    def send_notice(self, chat_id: str, text: str) -> bool:
        """Send one plain informational message (e.g. the registered email)."""

        token = self.config.verification_bot_token
        destination = (chat_id or "").strip()
        if not token or not destination:
            return False
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            with httpx.Client(timeout=self._timeout) as client:
                response = client.post(
                    url,
                    json={
                        "chat_id": destination,
                        "text": scrub_text(text),
                        "disable_web_page_preview": True,
                    },
                )
        except Exception as exc:  # delivery is best effort
            logger.warning(
                "Telegram notice failed",
                extra={"event": "auth_notice_failed", "reason": type(exc).__name__},
            )
            return False
        return response.status_code < 300
