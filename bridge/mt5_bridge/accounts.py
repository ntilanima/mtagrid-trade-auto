"""One gateway session request per trading account.

A session is bound to one login for its whole life.  Switching the account
underneath a running worker is exactly the failure mode this module exists to
prevent: identity is part of the request, validated before a process is
started, and re-verified by the terminal on every trade.

Credentials arrive over the authenticated, encrypted channel and live only in
the worker's memory.  The gateway persists nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

from .settings import BridgeSettings
from .terminal import BridgeError, LiveAccountRefused, _mask

__all__ = [
    "AccountSessionRequest",
    "InvalidAccountRequest",
    "parse_request",
]

ACCOUNT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
LOGIN_PATTERN = re.compile(r"^[0-9]{1,20}$")
SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._#-]{1,31}$")


class InvalidAccountRequest(BridgeError):
    """The session request cannot be honoured as written."""

    code = "INVALID_ACCOUNT_REQUEST"
    status = 422


class AccountSessionRequest(BaseModel):
    """Everything needed to authenticate one terminal, and nothing else."""

    account_id: str
    login: str
    password: SecretStr
    server: str
    environment: Literal["demo", "live"] = "demo"
    #: AM-2: the caller's claim that the Ubuntu deployment recorded a live
    #: authorisation for this account.  It is *not* a permission on its own —
    #: ``MT5_BRIDGE_ALLOW_LIVE`` and the terminal's own environment check still
    #: have to agree.  It exists so the gateway can refuse a live session that
    #: nobody claims to have authorised, and so the refusal is specific.
    live_authorised: bool = False
    terminal_path: str = ""
    symbol_suffix: str = ""
    magic: int = Field(default=770001, gt=0, le=2_147_483_647)
    symbols: list[str] = Field(default_factory=list)

    @field_validator("account_id")
    @classmethod
    def _account_id_shape(cls, value: str) -> str:
        text = (value or "").strip()
        if not ACCOUNT_ID_PATTERN.match(text):
            raise ValueError("account_id must be 1-64 characters of A-Z, 0-9, '-' or '_'")
        return text

    @field_validator("login")
    @classmethod
    def _login_shape(cls, value: str) -> str:
        text = (value or "").strip()
        if not LOGIN_PATTERN.match(text):
            raise ValueError("login must be the numeric MT5 account number")
        return text

    @field_validator("password")
    @classmethod
    def _password_present(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("password must not be empty")
        return value

    @field_validator("server")
    @classmethod
    def _server_present(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("server is required (for example 'EGM Securities-Demo')")
        return text

    @field_validator("symbols")
    @classmethod
    def _symbol_shapes(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value or []:
            text = str(item).strip().upper()
            if not SYMBOL_PATTERN.match(text):
                raise ValueError(f"{text!r} is not a valid symbol")
            if text not in cleaned:
                cleaned.append(text)
        return cleaned

    @model_validator(mode="after")
    def _live_needs_an_authorisation_claim(self) -> "AccountSessionRequest":
        """A live session must at least *claim* to be authorised (AM-2).

        The gateway cannot verify the claim — it has no database and must not get
        one (Article 1.9).  It can, however, refuse a live session that carries no
        claim at all, and ``parse_request`` refuses one the gateway itself is not
        willing to carry.  Two independent halves, both fail-closed.
        """

        if self.environment == "live" and not self.live_authorised:
            raise ValueError(
                "environment='live' requires live_authorised=true: the gateway "
                "will not open a real-money session nobody claims to have "
                "authorised"
            )
        return self

    def public(self) -> dict[str, Any]:
        """Dashboard-safe view: masked login, no password."""

        return {
            "account_id": self.account_id,
            "login": _mask(self.login),
            "server": self.server,
            "environment": self.environment,
            "live_authorised": self.live_authorised,
            "symbols": list(self.symbols),
            "magic": self.magic,
            "terminal_path_configured": bool(self.terminal_path),
        }

    def terminal_settings(self, base: BridgeSettings) -> BridgeSettings:
        """A BridgeSettings bound to this account, not to the bridge's own env."""

        return BridgeSettings(
            _env_file=None,
            mt5_login=self.login,
            mt5_password=self.password.get_secret_value(),
            mt5_server=self.server,
            mt5_terminal_path=self.terminal_path or base.mt5_terminal_path,
            mt5_symbol_suffix=self.symbol_suffix or base.mt5_symbol_suffix,
            mt5_magic=self.magic,
            mt5_deviation_points=base.mt5_deviation_points,
            mt5_bridge_symbols=",".join(self.symbols),
            mt5_bridge_token=base.token(),
            mt5_bridge_timeout_seconds=base.mt5_bridge_timeout_seconds,
            mt5_bridge_max_volume=base.mt5_bridge_max_volume,
            # AM-2: the terminal verifies the environment it was asked for, in
            # both directions, so the request's declaration has to reach it.
            mt5_bridge_account_environment=self.environment,
            mt5_bridge_allow_live=base.mt5_bridge_allow_live,
        )


def parse_request(
    payload: dict[str, Any], base: BridgeSettings
) -> AccountSessionRequest:
    """Validate a request against the gateway's own policy.

    Policy beyond the field shapes: the server must be allowed, the symbol list
    must be inside the gateway's allow-list, and an optional terminal root must
    contain the terminal path.
    """

    try:
        request = AccountSessionRequest.model_validate(payload)
    except Exception as exc:  # pydantic ValidationError
        raise InvalidAccountRequest(str(exc)) from exc

    # AM-2: the gateway's own half of the live decision.  A request cannot talk
    # this host into carrying real money; only its operator can, with
    # MT5_BRIDGE_ALLOW_LIVE=true in .env.bridge.
    if request.environment == "live" and not base.mt5_bridge_allow_live:
        raise InvalidAccountRequest(
            "this gateway does not carry live sessions; an operator must set "
            "MT5_BRIDGE_ALLOW_LIVE=true on the Windows host before one can be "
            "opened"
        )

    allowed_servers = base.allowed_servers
    if allowed_servers:
        lowered = {name.lower() for name in allowed_servers}
        if request.server.lower() not in lowered:
            raise InvalidAccountRequest(
                f"server {request.server!r} is not in MT5_BRIDGE_ALLOWED_SERVERS "
                f"({', '.join(allowed_servers)})"
            )

    gateway_symbols = {name.upper() for name in base.symbols}
    if request.symbols and not set(request.symbols) <= gateway_symbols:
        outside = sorted(set(request.symbols) - gateway_symbols)
        raise InvalidAccountRequest(
            "symbol(s) outside the gateway allow-list: " + ", ".join(outside)
        )
    if not request.symbols:
        request = request.model_copy(update={"symbols": list(base.symbols)})

    if request.terminal_path:
        candidate = Path(request.terminal_path)
        if not candidate.is_absolute():
            raise InvalidAccountRequest("terminal_path must be an absolute path")
        root = (base.mt5_bridge_terminal_root or "").strip()
        if root:
            try:
                candidate.resolve().relative_to(Path(root).resolve())
            except ValueError as exc:
                raise InvalidAccountRequest(
                    "terminal_path is outside MT5_BRIDGE_TERMINAL_ROOT"
                ) from exc

    return request
