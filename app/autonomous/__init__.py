"""Persistent autonomous trading service.

The service turns a registered, enabled account into a running supervised
engine worker, keeps it running across failures and process restarts, and halts
it when the operator disables autonomous trading or a safety condition requires
it.

Registration (a durable ``TradingEngineRecord``) is not the same thing as an
active worker; this service is what bridges the two.
"""

from app.autonomous.service import AutonomousTradingService, autonomous_service

__all__ = ["AutonomousTradingService", "autonomous_service"]
