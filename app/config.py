"""Application configuration for MtaaGrid Auto.

Configuration is loaded from environment variables and an optional local
``.env`` file.  Unsafe configurations (live trading, order execution) are
rejected during validation, so the process cannot start in an unsafe state.

No secret is ever logged: credentials are held as ``SecretStr`` and the
logging layer additionally scrubs token-like values.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ALLOWED_TRADING_MODES = ("research", "paper")
ALLOWED_PROVIDERS = ("synthetic", "ctrader")
ALLOWED_ACCOUNT_CURRENCIES = ("USD", "KES")
ALLOWED_ROUTING_MODES = ("mt5_only", "ctrader_only", "hybrid")

#: Exact phrase required before the execution layer may touch a **live**
#: account.  It is compared in full: no prefix, no case folding and no
#: default value, so it cannot be satisfied by accident.
LIVE_ACKNOWLEDGEMENT_PHRASE = "I ACCEPT THE RISK OF REAL-MONEY LOSS"


class Settings(BaseSettings):
    """Validated runtime settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    # --- application -------------------------------------------------
    app_name: str = "MtaaGrid Auto"
    app_version: str = "1.0.0"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    log_level: str = "INFO"
    log_json: bool = True

    # --- persistence --------------------------------------------------
    database_url: str = "sqlite:///./mtaagrid_auto.db"

    # --- safety -------------------------------------------------------
    trading_mode: Literal["research", "paper"] = "paper"
    live_trading_enabled: bool = False
    execution_enabled: bool = False

    # --- instruments --------------------------------------------------
    default_symbol: str = "EURUSD"
    default_timeframe: str = "H1"
    symbols: str = "EURUSD,GBPUSD,USDJPY,USDCHF,AUDUSD,USDCAD,NZDUSD"
    timeframes: str = "M5,M15,M30,H1,H4,D1"

    # --- account and risk ---------------------------------------------
    account_currency: Literal["USD", "KES"] = "USD"
    account_balance: float = Field(
        default=10_000.0,
        validation_alias=AliasChoices("ACCOUNT_BALANCE", "ACCOUNT_BALANCE_KES"),
    )
    #: Starting balance for simulated backtests.  Left unset it follows
    #: ``ACCOUNT_BALANCE`` so the two agree out of the box, but it can be set
    #: independently: the backtest ledger is simulated research and has no
    #: relationship to the stored paper account.
    backtest_starting_balance: float | None = None
    risk_per_trade_pct: float = 0.25
    daily_loss_limit_pct: float = 1.0
    max_daily_trades: int = 6
    max_open_positions: int = 3
    max_open_risk_pct: float = 1.0
    min_reward_risk: float = 1.5
    max_spread_pips: float = 2.0
    min_lot_size: float = 0.01
    lot_step: float = 0.01
    max_lot_size: float = 5.0
    contract_size: float = 100_000.0

    # Static conversion rates used for position sizing in account currency.
    # They are configuration, not live prices, and are documented as such.
    usd_jpy: float = 150.0
    usd_chf: float = 0.88
    usd_cad: float = 1.36
    usd_kes: float = 129.0

    # --- market data ---------------------------------------------------
    market_data_provider: Literal["synthetic", "ctrader"] = "synthetic"
    backtest_spread_pips: float = 1.0
    backtest_commission_per_lot: float = 3.5

    # --- cTrader (read-only; no order path exists) ---------------------
    ctrader_client_id: str = ""
    ctrader_client_secret: SecretStr = SecretStr("")
    ctrader_access_token: SecretStr = SecretStr("")
    ctrader_refresh_token: SecretStr = SecretStr("")
    ctrader_account_id: str = ""
    ctrader_is_demo: bool = True
    ctrader_api_approved: bool = False
    ctrader_host: str = "demo.ctraderapi.com"
    ctrader_port: int = 5035
    # Wire format for the read-only session.  Spotware serves length-prefixed
    # Protobuf on 5035 and JSON over a WebSocket on 5036; JSON sent to the
    # protobuf port is rejected, so "websocket" is the default.
    ctrader_transport_kind: Literal["websocket", "socket"] = "websocket"
    ctrader_ws_port: int = 5036
    ctrader_token_expires_at: datetime | None = None

    # Read-only network opt-in.  This is not an execution switch: the
    # transport can only authenticate and request historical trendbars.
    ctrader_transport_enabled: bool = False
    # Broker-specific symbol ids, e.g. "EURUSD=1,GBPUSD=2".
    ctrader_symbol_ids: str = ""
    # Some brokers add a suffix to the symbol name (e.g. "EURUSD.raw").
    ctrader_symbol_suffix: str = ""
    ctrader_rate_limit_per_second: float = 5.0
    ctrader_timeout_seconds: float = 15.0
    ctrader_max_retries: int = 2

    # --- execution layer (explicit, off by default) --------------------
    # This is deliberately separate from EXECUTION_ENABLED above: that flag
    # guards the research platform and stays false forever.  These settings
    # govern the opt-in execution layer, which submits real broker orders.
    execution_layer_enabled: bool = False
    execution_environment: Literal["demo", "live"] = "demo"
    # Must equal LIVE_ACKNOWLEDGEMENT_PHRASE before any live order.
    live_trading_acknowledgement: SecretStr = SecretStr("")
    broker_routing: Literal["mt5_only", "ctrader_only", "hybrid"] = "mt5_only"
    hybrid_primary: Literal["mt5", "ctrader"] = "mt5"
    # Sending the same signal to both brokers must be opted into explicitly.
    hybrid_dual_execution: bool = False

    # --- MT5 execution ------------------------------------------------
    # True runs the simulated terminal: no Windows terminal is required and no
    # broker is contacted.  Set it to false to use the bridge or the native
    # Windows integration.
    mt5_simulated: bool = True
    mt5_login: str = ""
    mt5_password: SecretStr = SecretStr("")
    mt5_server: str = ""
    mt5_terminal_path: str = ""
    # MQL5 Expert Advisor bridge (works where the Python package cannot).
    mt5_bridge_url: str = ""
    mt5_bridge_token: SecretStr = SecretStr("")
    mt5_symbol_suffix: str = ""
    mt5_magic: int = 770001
    mt5_deviation_points: int = 20
    mt5_timeout_seconds: float = 15.0
    mt5_max_retries: int = 2

    # --- cTrader execution --------------------------------------------
    # Needs a *separate* Spotware approval for the orders/positions scopes.
    ctrader_execution_enabled: bool = False
    # True runs a deterministic in-memory session (tests, paper rehearsal).
    # False opens the real orders-scope TLS session; it is never retried on
    # an ambiguous order failure.
    ctrader_execution_simulated: bool = True

    # --- optional notifications (never required) -----------------------
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""

    # --- validators ----------------------------------------------------
    @field_validator("live_trading_enabled")
    @classmethod
    def _no_live_trading(cls, value: bool) -> bool:
        if value:
            raise ValueError(
                "Live trading is permanently disabled in MtaaGrid Auto. "
                "Remove LIVE_TRADING_ENABLED from the environment."
            )
        return value

    @field_validator("execution_enabled")
    @classmethod
    def _no_order_execution(cls, value: bool) -> bool:
        if value:
            raise ValueError(
                "Order execution does not exist in MtaaGrid Auto. "
                "Remove EXECUTION_ENABLED from the environment."
            )
        return value

    @field_validator("risk_per_trade_pct")
    @classmethod
    def _risk_per_trade_range(cls, value: float) -> float:
        if not 0 < value <= 5:
            raise ValueError("risk_per_trade_pct must be greater than 0 and at most 5")
        return value

    @field_validator("backtest_starting_balance")
    @classmethod
    def _backtest_balance_positive(cls, value: float | None) -> float | None:
        if value is not None and value <= 0:
            raise ValueError("backtest_starting_balance must be positive when set")
        return value

    @field_validator("daily_loss_limit_pct")
    @classmethod
    def _daily_loss_range(cls, value: float) -> float:
        if not 0 < value <= 20:
            raise ValueError("daily_loss_limit_pct must be greater than 0 and at most 20")
        return value

    @field_validator("max_open_risk_pct")
    @classmethod
    def _open_risk_range(cls, value: float) -> float:
        if not 0 < value <= 10:
            raise ValueError("max_open_risk_pct must be greater than 0 and at most 10")
        return value

    @field_validator("ctrader_rate_limit_per_second")
    @classmethod
    def _ctrader_rate_range(cls, value: float) -> float:
        if not 0 < value <= 50:
            raise ValueError("ctrader_rate_limit_per_second must be greater than 0 and at most 50")
        return value

    @field_validator("ctrader_timeout_seconds")
    @classmethod
    def _ctrader_timeout_range(cls, value: float) -> float:
        if not 1 <= value <= 120:
            raise ValueError("ctrader_timeout_seconds must be between 1 and 120")
        return value

    @field_validator("ctrader_ws_port", "ctrader_port")
    @classmethod
    def _ctrader_port_range(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("cTrader ports must be between 1 and 65535")
        return value

    @field_validator("ctrader_max_retries")
    @classmethod
    def _ctrader_retry_range(cls, value: int) -> int:
        if not 0 <= value <= 5:
            raise ValueError("ctrader_max_retries must be between 0 and 5")
        return value

    @field_validator("max_open_positions", "max_daily_trades")
    @classmethod
    def _positive_int(cls, value: int) -> int:
        if value < 1:
            raise ValueError("value must be at least 1")
        return value

    @field_validator("min_lot_size", "lot_step", "max_lot_size")
    @classmethod
    def _lot_bounds(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("lot sizes must be positive")
        return value

    @model_validator(mode="after")
    def _lot_consistency(self) -> "Settings":
        if self.min_lot_size < self.lot_step:
            raise ValueError("min_lot_size must be at least lot_step")
        if self.max_lot_size < self.min_lot_size:
            raise ValueError("max_lot_size must be at least min_lot_size")
        return self

    @field_validator("mt5_timeout_seconds")
    @classmethod
    def _mt5_timeout_range(cls, value: float) -> float:
        if not 1 <= value <= 120:
            raise ValueError("mt5_timeout_seconds must be between 1 and 120")
        return value

    @field_validator("mt5_max_retries")
    @classmethod
    def _mt5_retry_range(cls, value: int) -> int:
        if not 0 <= value <= 5:
            raise ValueError("mt5_max_retries must be between 0 and 5")
        return value

    @field_validator("mt5_deviation_points")
    @classmethod
    def _mt5_deviation_range(cls, value: int) -> int:
        if not 0 <= value <= 200:
            raise ValueError("mt5_deviation_points must be between 0 and 200")
        return value

    @field_validator("mt5_magic")
    @classmethod
    def _mt5_magic_positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("mt5_magic must be a positive integer")
        return value

    @model_validator(mode="after")
    def _execution_guard(self) -> "Settings":
        """Refuse a configuration that could reach a live account by accident."""

        if self.hybrid_dual_execution and self.broker_routing != "hybrid":
            raise ValueError(
                "hybrid_dual_execution requires broker_routing=hybrid; one signal "
                "is never sent to both brokers implicitly"
            )
        if self.execution_environment == "live" and not self.execution_layer_enabled:
            raise ValueError(
                "execution_environment=live requires execution_layer_enabled=true"
            )
        if self.execution_environment == "live":
            acknowledgement = self.live_trading_acknowledgement.get_secret_value()
            if acknowledgement.strip() != LIVE_ACKNOWLEDGEMENT_PHRASE:
                raise ValueError(
                    "live execution requires LIVE_TRADING_ACKNOWLEDGEMENT to be "
                    "exactly the documented phrase"
                )
        if self.ctrader_execution_enabled and not self.ctrader_api_approved:
            raise ValueError(
                "ctrader_execution_enabled requires CTRADER_API_APPROVED=true: the "
                "orders scope needs its own approval"
            )
        return self

    # --- convenience ---------------------------------------------------
    @property
    def symbol_list(self) -> list[str]:
        return [item.strip().upper() for item in self.symbols.split(",") if item.strip()]

    @property
    def timeframe_list(self) -> list[str]:
        return [item.strip().upper() for item in self.timeframes.split(",") if item.strip()]

    @property
    def paper_starting_balance(self) -> float:
        """Balance used when the simulated paper account is first created."""

        return float(self.account_balance)

    @property
    def resolved_backtest_starting_balance(self) -> float:
        """Balance a backtest starts from when the request does not override it.

        This is deliberately its own setting: a backtest is a simulated
        research run and must not silently inherit (or mutate) the paper
        account balance.
        """

        if self.backtest_starting_balance is not None:
            return float(self.backtest_starting_balance)
        return float(self.account_balance)

    @property
    def risk_budget_per_trade(self) -> float:
        """Maximum account-currency loss allowed for a single planned trade."""

        return round(float(self.account_balance) * self.risk_per_trade_pct / 100.0, 2)

    @property
    def is_safe(self) -> bool:
        return (
            not self.live_trading_enabled
            and not self.execution_enabled
            and self.trading_mode in ALLOWED_TRADING_MODES
        )

    @property
    def ctrader_symbol_map(self) -> dict[str, int]:
        """Parse ``CTRADER_SYMBOL_IDS`` into ``{symbol: broker_id}``."""

        mapping: dict[str, int] = {}
        for chunk in self.ctrader_symbol_ids.split(","):
            entry = chunk.strip()
            if not entry:
                continue
            symbol, separator, raw_id = entry.partition("=")
            if not separator or not symbol.strip() or not raw_id.strip():
                raise ValueError(
                    f"entry {entry!r} must look like EURUSD=1 "
                    "(symbol=broker symbol id)"
                )
            try:
                symbol_id = int(raw_id.strip())
            except ValueError as exc:
                raise ValueError(f"entry {entry!r} has a non-numeric symbol id") from exc
            if symbol_id <= 0:
                raise ValueError(f"entry {entry!r} must use a positive symbol id")
            mapping[symbol.strip().upper()] = symbol_id
        return mapping

    @property
    def ctrader_credentials_present(self) -> bool:
        return bool(
            self.ctrader_client_id
            and self.ctrader_client_secret.get_secret_value()
            and self.ctrader_access_token.get_secret_value()
        )

    @property
    def live_acknowledgement_ok(self) -> bool:
        """True only for an exact match with the documented phrase."""

        return (
            self.live_trading_acknowledgement.get_secret_value().strip()
            == LIVE_ACKNOWLEDGEMENT_PHRASE
        )

    @property
    def execution_environment_value(self) -> str:
        return self.execution_environment

    @property
    def mt5_credentials_present(self) -> bool:
        return bool(
            self.mt5_login and self.mt5_password.get_secret_value() and self.mt5_server
        )


settings = Settings()
