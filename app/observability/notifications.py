"""Out-of-band notifications (Telegram), monitoring only.

Design rules:

* **Disabled by default.**  Nothing is sent unless ``TELEGRAM_BOT_TOKEN`` and
  ``TELEGRAM_CHAT_ID`` are both set, so a fresh checkout cannot spam anyone.
* **Monitoring only.**  There is no inbound command path: this module can only
  send text, never receive, and it has no connection to the execution layer.
  A Telegram message can never open, close or resize anything.
* **Never throws.**  Notification failures are logged at WARNING and swallowed;
  an unreachable chat must not break a trading decision or an HTTP request.
* **Never leaks a secret.**  Messages pass through the same redaction filter as
  logs, and the bot token is only ever placed in the request URL.
* **Rate limited.**  At most ``max_per_minute`` messages are sent; the rest are
  counted and dropped.  A flapping connection must not become a spam loop.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import httpx

from app.config import Settings, settings
from app.observability.logging import scrub_text

__all__ = [
    "EVENTS",
    "Notifier",
    "get_notifier",
    "notify",
    "notify_async",
    "reset_notifier",
]

logger = logging.getLogger(__name__)

#: Every event the platform emits.  Kept explicit so the documented contract
#: and the code cannot drift apart.
EVENTS = (
    "bot_started",
    "bot_stopped",
    "market_data_failure",
    "broker_connection_failure",
    "signal_generated",
    "risk_rejected",
    "paper_trade_opened",
    "paper_trade_closed",
    "daily_summary",
    "drawdown_warning",
    "kill_switch",
    "system_exception",
    #: The Settings "send a test" button. It used to reuse ``system_exception``, which is
    #: classified critical — so every connectivity test wrote a CRITICAL exception into the
    #: durable log and a severity filter showed five false alarms.
    "notification_test",
    # --- M6: one engine per account, so the events name the account ----------
    "engine_started",
    "engine_stopped",
    "engine_paused",
    "engine_error",
    "engine_policy_pause",
    "order_submitted",
    "order_rejected",
    "exposure_blocked",
    # --- MT5 connector: one demo session per account --------------------------
    "mt5_connected",
    "mt5_disconnected",
    "mt5_demo_verified",
    "mt5_account_refused",
    "mt5_sync_failure",
    "mt5_market_data_unavailable",
    # --- changes and refusals an admin must hear about ------------------------
    #: Every one of these is emitted where the change actually happens, so the
    #: record and the message cannot disagree. None of them can place an order.
    "settings_changed",
    "settings_reset",
    "config_rollback",
    "account_registered",
    "account_updated",
    "account_retired",
    "account_credentials_written",
    "account_credentials_cleared",
    "live_authorisation_granted",
    "live_authorisation_requested",
    "live_authorisation_revoked",
    "kill_switch_released",
    "quote_feed_started",
    "quote_feed_stopped",
    "deployment_secret_changed",
    "mt5_transport_changed",
    "auth_login_failed",
    "auth_account_locked",
    "backtest_completed",
)


class Notifier:
    """Sends monitoring messages, or quietly does nothing when unconfigured."""

    def __init__(
        self,
        config: Settings | None = None,
        *,
        sender: Callable[[str, str], bool] | None = None,
        max_per_minute: int = 20,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.config = config or settings
        self._sender = sender or self._send_telegram
        self._limit = max(1, max_per_minute)
        self._window: deque[float] = deque()
        self._lock = threading.Lock()
        self._timeout = timeout_seconds
        self.sent = 0
        self.suppressed = 0
        self.failures = 0

    @property
    def chats(self) -> list[str]:
        """Every chat this process delivers to, in order, without duplicates.

        ``TELEGRAM_CHAT_ID`` is the operator channel. ``TELEGRAM_ADMIN_CHAT_ID``
        is the admin's own phone: when it is set, every message goes there too,
        because "the admin hears about changes" is a routing promise, not a second
        event catalogue. An empty admin id leaves the single-channel behaviour
        untouched.
        """

        primary = (self.config.telegram_chat_id or "").strip()
        admin = (self.config.telegram_admin_chat_id or "").strip()
        targets = [chat for chat in (primary, admin) if chat]
        return list(dict.fromkeys(targets))

    @property
    def enabled(self) -> bool:
        return bool(self.config.telegram_bot_token.get_secret_value() and self.chats)

    def _rate_limited(self) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            while self._window and self._window[0] <= cutoff:
                self._window.popleft()
            if len(self._window) >= self._limit:
                self.suppressed += 1
                return True
            self._window.append(now)
            return False

    def _send_telegram(self, text: str, chat_id: str) -> bool:
        token = self.config.telegram_bot_token.get_secret_value()
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        with httpx.Client(timeout=self._timeout) as client:
            response = client.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                },
            )
        return response.status_code < 300

    def _allowed_by_policy(self, event: str) -> bool:
        """Respect the operator's event selection; never fail because of it."""

        try:
            from app.runtime_config.service import runtime

            return runtime.notifications_allowed(event)
        except Exception:  # pragma: no cover - settings store unavailable
            return True

    def render(self, event: str, message: str, **fields: Any) -> str:
        """The exact text that would be sent (used by the preview endpoint)."""

        details = " ".join(
            f"{key}={value}" for key, value in fields.items() if value is not None
        )
        text = scrub_text(f"[MtaaGrid Auto] {event}\n{message}")
        if details:
            text += f"\n{scrub_text(details)}"
        return text

    def send(self, event: str, message: str, **fields: Any) -> bool:
        """Send one event.  Returns ``True`` only when it was delivered.

        The event is recorded in durable history *first*, whether or not any
        channel is configured: an event that could not be delivered is exactly the
        one an operator needs to see later.
        """

        event_id = self._record(event, message, fields)

        if not self.enabled:
            self._mark(event_id, "skipped")
            return False
        if not self._allowed_by_policy(event):
            self._mark(event_id, "suppressed")
            logger.debug(
                "Notification suppressed by policy",
                extra={"event": "notification_policy_skipped", "reason": event},
            )
            return False
        if self._rate_limited():
            logger.warning(
                "Notification suppressed by rate limit",
                extra={"event": "notification_suppressed", "reason": event},
            )
            self._mark(event_id, "suppressed", error="rate limited")
            return False

        text = self.render(event, message, **fields)
        delivered_any = False
        failures: list[str] = []
        for chat in self.chats:
            try:
                if self._sender(text, chat):
                    delivered_any = True
                    self.sent += 1
                else:
                    failures.append(chat)
                    self.failures += 1
            except Exception as exc:  # never propagate: notifications are optional
                failures.append(f"{chat}:{type(exc).__name__}")
                self.failures += 1
                logger.warning(
                    "Notification delivery failed",
                    extra={
                        "event": "notification_failed",
                        "reason": type(exc).__name__,
                    },
                )
        if delivered_any and not failures:
            self._mark(event_id, "delivered")
        elif delivered_any:
            #: One channel took it and another did not. Reporting "delivered"
            #: hides a broken admin phone; reporting "failed" hides the operator
            #: message that did arrive. The status names both.
            self._mark(event_id, "partial", error=", ".join(failures))
        else:
            self._mark(event_id, "failed", error=", ".join(failures) or "channel refused")
        return delivered_any

    # --- durable history ----------------------------------------------
    @staticmethod
    def _record(event: str, message: str, fields: dict[str, Any]) -> int | None:
        """Store the event.  Never raises: history is a courtesy, not a control."""

        try:
            from app.observability import store

            return store.record(event, message, fields=fields)
        except Exception:  # noqa: BLE001
            return None

    def _mark(self, event_id: int | None, status: str, *, error: str = "") -> None:
        try:
            from app.observability import store

            store.update_delivery(
                event_id,
                status,
                channel="telegram" if self.enabled else "",
                error=error,
            )
        except Exception:  # noqa: BLE001
            pass

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "channel": "telegram" if self.enabled else "none",
            "monitoring_only": True,
            #: Counts, not chat ids: enough to answer "is the admin's phone on the
            #: list?" without putting a phone number in an API response.
            "recipients": len(self.chats),
            "admin_recipient_configured": bool(
                (self.config.telegram_admin_chat_id or "").strip()
            ),
            "sent": self.sent,
            "suppressed": self.suppressed,
            "failures": self.failures,
            "events": list(EVENTS),
        }


_NOTIFIER: Notifier | None = None
_NOTIFIER_LOCK = threading.Lock()


def get_notifier(config: Settings | None = None) -> Notifier:
    global _NOTIFIER
    with _NOTIFIER_LOCK:
        if _NOTIFIER is None:
            _NOTIFIER = Notifier(config)
        return _NOTIFIER


def reset_notifier(notifier: Notifier | None = None) -> None:
    """Replace the process notifier.  Tests use this to inject a fake sender."""

    global _NOTIFIER
    with _NOTIFIER_LOCK:
        _NOTIFIER = notifier


def notify(event: str, message: str, **fields: Any) -> bool:
    """Send one notification on the shared notifier.  Never raises."""

    if event not in EVENTS:  # a typo must not silently create a new channel
        logger.warning(
            "Unknown notification event",
            extra={"event": "notification_unknown", "reason": event},
        )
    return get_notifier().send(event, message, **fields)


def notify_async(event: str, message: str, **fields: Any) -> None:
    """Send in a daemon thread so a trading tick never waits for Telegram.

    The delivery is optional and the outcome is not read: a slow or unreachable
    chat must not stall an engine, and a failed message must never change a
    trading decision.
    """

    try:
        thread = threading.Thread(
            target=notify,
            args=(event, message),
            kwargs=fields,
            name=f"notify-{event}",
            daemon=True,
        )
        thread.start()
    except Exception:  # pragma: no cover - the platform must not care
        logger.warning(
            "Notification could not be queued",
            extra={"event": "notification_queue_failed", "reason": event},
        )
