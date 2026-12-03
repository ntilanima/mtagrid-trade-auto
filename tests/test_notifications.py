"""Telegram monitoring: opt-in, redacted, rate limited, never fatal."""

from __future__ import annotations

from app.config import Settings
from app.observability.notifications import EVENTS, Notifier, notify, reset_notifier


def config(**overrides) -> Settings:
    values = dict(_env_file=None)
    values.update(overrides)
    return Settings(**values)


def enabled_config() -> Settings:
    return config(telegram_bot_token="123456:abc-DEF", telegram_chat_id="42")


def test_notifications_are_off_without_credentials():
    notifier = Notifier(config())
    assert notifier.enabled is False
    assert notifier.send("bot_started", "hello") is False
    assert notifier.sent == 0


def test_a_configured_notifier_sends_the_event_and_fields():
    sent: list[tuple[str, str]] = []

    def sender(text: str, chat_id: str) -> bool:
        sent.append((text, chat_id))
        return True

    notifier = Notifier(enabled_config(), sender=sender)
    assert notifier.enabled is True
    assert notifier.send("paper_trade_opened", "opened", symbol="EURUSD") is True
    text, chat_id = sent[0]
    assert chat_id == "42"
    assert "paper_trade_opened" in text
    assert "symbol=EURUSD" in text


def test_a_secret_is_redacted_before_it_is_sent():
    sent: list[str] = []
    notifier = Notifier(enabled_config(), sender=lambda text, _chat: sent.append(text) or True)
    notifier.send("system_exception", "login failed with password=hunter2")
    notifier.send("system_exception", "header Bearer abc.def.ghi")
    assert "hunter2" not in sent[0]
    assert "***REDACTED***" in sent[0]
    assert "abc.def.ghi" not in sent[1]


def test_messages_are_rate_limited():
    sent: list[str] = []
    notifier = Notifier(
        enabled_config(),
        sender=lambda text, _chat: sent.append(text) or True,
        max_per_minute=2,
    )
    assert notifier.send("bot_started", "1") is True
    assert notifier.send("bot_started", "2") is True
    assert notifier.send("bot_started", "3") is False
    assert notifier.suppressed == 1
    assert len(sent) == 2


def test_a_delivery_failure_is_swallowed_and_counted():
    def broken(_text: str, _chat: str) -> bool:
        raise RuntimeError("network down")

    notifier = Notifier(enabled_config(), sender=broken)
    assert notifier.send("bot_started", "hello") is False
    assert notifier.failures == 1


def test_the_status_payload_declares_monitoring_only():
    status = Notifier(enabled_config()).status()
    assert status["monitoring_only"] is True
    assert status["channel"] == "telegram"
    assert set(EVENTS) <= set(status["events"])
    for event in (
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
    ):
        assert event in EVENTS


def test_the_module_level_helper_uses_the_shared_notifier():
    sent: list[str] = []
    reset_notifier(
        Notifier(
            enabled_config(),
            sender=lambda text, _chat: sent.append(text) or True,
        )
    )
    try:
        assert notify("kill_switch", "halted") is True
        assert sent and "kill_switch" in sent[0]
    finally:
        reset_notifier(None)
