"""Telegram integration: an outbound messaging and verification channel.

This package cannot place, close or resize an order and has no inbound command
path. It carries notifications and one-time account codes only.
"""

from app.telegram.settings import TelegramConfigError, TelegramSettings, telegram_settings

__all__ = ["TelegramConfigError", "TelegramSettings", "telegram_settings"]
