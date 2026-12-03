"""Errors raised by broker adapters and the execution layer.

Every error carries a stable ``code`` so API responses and logs can be
matched without parsing a message.  No error ever carries a credential:
messages describe the operation, not the connection secrets.
"""

from __future__ import annotations


class BrokerError(RuntimeError):
    """Base class for every broker/execution failure."""

    code = "BROKER_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code


class ExecutionDisabled(BrokerError):
    """The execution layer is switched off (the default)."""

    code = "EXECUTION_DISABLED"


class LiveTradingRefused(BrokerError):
    """A live (real-money) operation was attempted without full authorisation."""

    code = "LIVE_TRADING_REFUSED"


class BrokerNotConfigured(BrokerError):
    """Credentials, approval or a symbol mapping are missing."""

    code = "BROKER_NOT_CONFIGURED"


class BrokerConnectionError(BrokerError):
    """The adapter could not reach (or stay connected to) the broker."""

    code = "BROKER_CONNECTION_ERROR"


class BrokerUnavailable(BrokerError):
    """The broker integration is not available on this host.

    MT5 needs a Windows terminal (or the MQL5 bridge); the cTrader execution
    path needs the Open API ``orders`` scope approval.
    """

    code = "BROKER_UNAVAILABLE"


class BrokerTimeout(BrokerError):
    """A broker call exceeded its timeout."""

    code = "BROKER_TIMEOUT"


class BrokerRejected(BrokerError):
    """The broker refused the request (invalid volume, market closed, ...)."""

    code = "BROKER_REJECTED"

    def __init__(self, message: str, *, code: str = "BROKER_REJECTED") -> None:
        super().__init__(message, code=code)


class DuplicateOrderError(BrokerError):
    """An order with this idempotency key has already been submitted."""

    code = "DUPLICATE_ORDER"


class OrderNotFound(BrokerError):
    """No local record exists for the requested order or position."""

    code = "ORDER_NOT_FOUND"


class KillSwitchEngaged(BrokerError):
    """Trading is halted; new orders are refused until it is released."""

    code = "KILL_SWITCH_ENGAGED"


class RiskLimitBreached(BrokerError):
    """The independent risk engine refused the trade."""

    code = "RISK_LIMIT_BREACHED"

    def __init__(self, message: str, *, codes: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.codes = codes


__all__ = [
    "BrokerConnectionError",
    "BrokerError",
    "BrokerNotConfigured",
    "BrokerRejected",
    "BrokerTimeout",
    "BrokerUnavailable",
    "DuplicateOrderError",
    "ExecutionDisabled",
    "KillSwitchEngaged",
    "LiveTradingRefused",
    "OrderNotFound",
    "RiskLimitBreached",
]
