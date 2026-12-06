"""Configuration for the provider-facing MT5 bridge.

This service is the third MT5 transport: it implements the **same** HTTP contract
as ``bridge/mt5_bridge`` (so the application is unchanged) but is backed by a
managed MT5 provider instead of a local terminal.

Two settings decide money, and both fail closed:

* ``MT5_PROVIDER_ALLOW_LIVE`` (default ``false``) is this host's half of the
  two-key live rule. Even with it on, a live session still needs the caller's
  claim that the account carries a recorded authorisation, and the application
  still needs its own conjunction and per-account authorisation.
* ``MT5_PROVIDER_SIMULATED`` (default ``true``) says whether the provider client
  is the deterministic simulator shipped here or a real vendor client. A
  deployment must set it to ``false`` **and** install a real client; there is no
  silent fallback in either direction.

``MT5_PROVIDER_CUSTODY`` is deliberately reported by ``/health``: a managed
provider holds the MT5 password, and the platform says so instead of implying the
gateway's "no third party" guarantee (Constitution Article 4).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = ["DEFAULT_SYMBOLS", "ProviderConfigError", "ProviderSettings"]

#: The instruments this service will accept. Deliberately a local copy: the
#: provider bridge is its own deployable and must not import the terminal bridge.
DEFAULT_SYMBOLS: tuple[str, ...] = (
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "USDCHF",
    "AUDUSD",
    "USDCAD",
    "NZDUSD",
)


class ProviderConfigError(RuntimeError):
    """The service cannot run as configured; start-up refuses."""


class ProviderSettings(BaseSettings):
    """Everything the provider bridge reads, from ``.env.provider`` or the env."""

    model_config = SettingsConfigDict(
        env_file=".env.provider",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- caller authentication (the Ubuntu application) ----------------
    mt5_provider_token: SecretStr = SecretStr("")
    mt5_provider_min_token_length: int = Field(default=16, ge=8, le=128)

    # --- service binding ----------------------------------------------
    mt5_provider_host: str = "127.0.0.1"
    mt5_provider_port: int = Field(default=8790, ge=1, le=65_535)

    # --- what this host will carry ------------------------------------
    mt5_provider_symbols: str = ",".join(DEFAULT_SYMBOLS)
    mt5_provider_allowed_servers: str = ""
    mt5_provider_max_sessions: int = Field(default=4, ge=1, le=32)
    mt5_provider_idle_ttl_seconds: int = Field(default=900, ge=60, le=86_400)
    mt5_provider_timeout_seconds: float = Field(default=20.0, gt=0, le=300)
    mt5_provider_max_volume: float = Field(default=5.0, gt=0)

    #: AM-2's mirror: may this host carry a real-money session at all?
    mt5_provider_allow_live: bool = False

    #: TLS terminated by this service (unused behind a proxy).
    mt5_provider_tls_certfile: str = ""
    mt5_provider_tls_keyfile: str = ""

    # --- provider identity, disclosed by /health -----------------------
    mt5_provider_name: str = "simulated"
    mt5_provider_custody: str = (
        "managed provider (holds the MT5 login; the gateway does not)"
    )
    #: True only for the deterministic simulator in ``provider.py``.
    mt5_provider_simulated: bool = True

    # --- simulator behaviour (ignored by a real client) ---------------
    #: What the simulated provider claims about the account it serves. Setting
    #: this to the opposite of a session's declaration is how the tests prove the
    #: environment is verified in both directions.
    mt5_provider_environment: Literal["demo", "live"] = "demo"
    mt5_provider_server: str = "EGM Securities-Demo"
    mt5_provider_balance: float = 10_000.0
    mt5_provider_currency: str = "USD"
    mt5_provider_leverage: float = 100.0

    @field_validator("mt5_provider_symbols")
    @classmethod
    def _symbols_present(cls, value: str) -> str:
        names = [part.strip().upper() for part in (value or "").split(",")]
        names = [name for name in names if name]
        if not names:
            raise ValueError("MT5_PROVIDER_SYMBOLS must list at least one symbol")
        return ",".join(dict.fromkeys(names))

    # --- derived -------------------------------------------------------
    def token(self) -> str:
        return self.mt5_provider_token.get_secret_value().strip()

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(part for part in self.mt5_provider_symbols.split(",") if part)

    @property
    def allowed_servers(self) -> tuple[str, ...]:
        return tuple(
            part.strip()
            for part in (self.mt5_provider_allowed_servers or "").split(",")
            if part.strip()
        )

    @property
    def tls_enabled(self) -> bool:
        return bool(self.mt5_provider_tls_certfile or self.mt5_provider_tls_keyfile)

    def require_usable(self) -> None:
        """Refuse to serve a configuration that cannot be safe.

        An unauthenticated order surface is the one failure this service must
        never reach, so a missing or short token stops it at start-up rather than
        answering 401 to everybody and 200 to nobody.
        """

        token = self.token()
        if not token:
            raise ProviderConfigError(
                "MT5_PROVIDER_TOKEN is required: this service can submit orders "
                "and refuses to run without a shared secret."
            )
        if len(token) < self.mt5_provider_min_token_length:
            raise ProviderConfigError(
                "MT5_PROVIDER_TOKEN must be at least "
                f"{self.mt5_provider_min_token_length} characters"
            )
        if self.mt5_provider_allow_live and self.mt5_provider_simulated:
            raise ProviderConfigError(
                "MT5_PROVIDER_ALLOW_LIVE=true is refused while "
                "MT5_PROVIDER_SIMULATED=true: a simulator cannot carry real money, "
                "and this combination would look like it could."
            )
        if self.tls_enabled and not (
            self.mt5_provider_tls_certfile and self.mt5_provider_tls_keyfile
        ):
            raise ProviderConfigError(
                "both MT5_PROVIDER_TLS_CERTFILE and MT5_PROVIDER_TLS_KEYFILE are "
                "required to serve TLS"
            )
