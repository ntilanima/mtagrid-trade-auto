"""Configuration for the Windows MT5 bridge.

The environment variable names deliberately match the ones the Ubuntu
application already documents in ``.env.example`` (``MT5_LOGIN``,
``MT5_PASSWORD``, ``MT5_SERVER``, ``MT5_BRIDGE_TOKEN``, ...) with a
``MT5_BRIDGE_`` prefix for the settings that only make sense on the Windows
host. The bridge reads its own ``.env.bridge`` file, so the terminal password
never has to be copied into the trading application's environment.
"""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("mt5_bridge")

#: Symbols the bridge will accept. Anything else is refused before the
#: terminal is touched, so a typo can never place an order on a random symbol.
DEFAULT_SYMBOLS: tuple[str, ...] = (
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "USDCHF",
    "AUDUSD",
    "USDCAD",
    "NZDUSD",
)


class BridgeSettings(BaseSettings):
    """Everything the bridge needs, read from the Windows host's environment."""

    model_config = SettingsConfigDict(
        env_file=".env.bridge",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- terminal account (never logged, never returned) --------------
    mt5_login: str = ""
    mt5_password: SecretStr = SecretStr("")
    mt5_server: str = ""
    mt5_terminal_path: str = ""
    mt5_symbol_suffix: str = ""
    mt5_magic: int = 770001
    mt5_deviation_points: int = 20

    # --- bridge service ----------------------------------------------
    mt5_bridge_token: SecretStr = SecretStr("")
    mt5_bridge_host: str = "127.0.0.1"
    mt5_bridge_port: int = 8765
    mt5_bridge_symbols: str = ",".join(DEFAULT_SYMBOLS)
    mt5_bridge_timeout_seconds: float = Field(default=20.0, gt=0, le=300)
    mt5_bridge_max_volume: float = Field(default=5.0, gt=0)
    #: A shared secret shorter than this is refused at start-up. A one-character
    #: token is not authentication.
    mt5_bridge_min_token_length: int = Field(default=16, ge=8, le=128)
    mt5_bridge_tls_certfile: str = ""
    mt5_bridge_tls_keyfile: str = ""

    # --- multi-account gateway (M3) -----------------------------------
    #: How many terminal sessions this gateway may run at once.  Each session is
    #: its own OS process because ``MetaTrader5`` is a single global connection
    #: per process; the cap is a resource guard, not a licence limit.
    mt5_bridge_max_sessions: int = Field(default=4, ge=1, le=32)
    #: A session that has been idle for this long is stopped by the reaper.
    mt5_bridge_idle_ttl_seconds: int = Field(default=900, ge=60, le=86_400)
    #: Comma-separated broker servers this gateway will authenticate against.
    #: Empty means "any server the operator configures", which is why the login
    #: is still re-verified on every trade.
    mt5_bridge_allowed_servers: str = ""
    #: When set, a session's terminal path must live under this directory.  It
    #: stops a request from pointing the gateway at an arbitrary executable.
    mt5_bridge_terminal_root: str = ""
    #: AM-2: may this gateway carry a **live** (real-money) session at all?
    #: Default ``false``, and a live session request is refused while it is off.
    #: This is the Windows half of a two-host decision: the Ubuntu deployment
    #: decides policy (the AM-1 conjunction plus the account's own recorded
    #: authorisation) and this switch decides whether *this host* will carry it
    #: out.  The gateway never reads the application database, so it can only
    #: refuse a live session — it can never grant one on its own.
    mt5_bridge_allow_live: bool = False
    #: AM-2: which environment this terminal session declared.  Set by the
    #: gateway from the session request, never by ``.env.bridge``; it is what the
    #: terminal compares the broker's own account classification against.
    mt5_bridge_account_environment: Literal["demo", "live"] = "demo"

    @field_validator("mt5_symbol_suffix")
    @classmethod
    def _suffix_shape(cls, value: str) -> str:
        value = (value or "").strip()
        if value and not value.startswith((".", "#", "_", "-")):
            raise ValueError(
                "MT5_SYMBOL_SUFFIX must be the broker's suffix including its "
                "separator, for example '.r' or '#EGM'"
            )
        return value

    @field_validator("mt5_bridge_symbols")
    @classmethod
    def _symbol_list(cls, value: str) -> str:
        names = [part.strip().upper() for part in (value or "").split(",")]
        names = [name for name in names if name]
        if not names:
            raise ValueError("MT5_BRIDGE_SYMBOLS must list at least one symbol")
        return ",".join(names)

    # --- derived ------------------------------------------------------
    @property
    def symbols(self) -> tuple[str, ...]:
        """Application symbols, in the order configured."""

        return tuple(part for part in self.mt5_bridge_symbols.split(",") if part)

    def broker_symbols(self) -> tuple[str, ...]:
        """The exact terminal symbol names, with the broker suffix applied."""

        suffix = self.mt5_symbol_suffix
        return tuple(name + suffix for name in self.symbols)

    def token(self) -> str:
        return self.mt5_bridge_token.get_secret_value()

    def require_usable(self) -> None:
        """Fail closed at start-up instead of serving requests that cannot work.

        Since M3 the gateway is multi-account, so a default terminal login is
        *optional*: accounts are added through ``POST /accounts/{id}`` with their
        own credentials.  What remains mandatory is the shared secret, because an
        unauthenticated gateway can submit orders.
        """

        token = self.token()
        if not token:
            raise BridgeConfigError(
                "MT5_BRIDGE_TOKEN is required: the bridge refuses to run without "
                "a shared secret, because an unauthenticated bridge can submit orders."
            )
        if len(token) < self.mt5_bridge_min_token_length:
            raise BridgeConfigError(
                f"MT5_BRIDGE_TOKEN must be at least "
                f"{self.mt5_bridge_min_token_length} characters"
            )
        if self.tls_enabled and not (self.mt5_bridge_tls_certfile and self.mt5_bridge_tls_keyfile):
            raise BridgeConfigError(
                "both MT5_BRIDGE_TLS_CERTFILE and MT5_BRIDGE_TLS_KEYFILE are required "
                "to serve TLS"
            )

    @property
    def legacy_account_configured(self) -> bool:
        """Whether the single-account ``.env.bridge`` login is complete."""

        return bool(
            self.mt5_login
            and self.mt5_password.get_secret_value()
            and self.mt5_server
        )

    @property
    def tls_enabled(self) -> bool:
        return bool(self.mt5_bridge_tls_certfile or self.mt5_bridge_tls_keyfile)

    @property
    def allowed_servers(self) -> tuple[str, ...]:
        return tuple(
            part.strip()
            for part in (self.mt5_bridge_allowed_servers or "").split(",")
            if part.strip()
        )


class BridgeConfigError(RuntimeError):
    """The bridge is misconfigured and must not serve requests."""


__all__ = ["BridgeConfigError", "BridgeSettings", "DEFAULT_SYMBOLS"]
