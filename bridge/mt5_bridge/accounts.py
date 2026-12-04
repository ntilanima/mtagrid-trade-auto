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
    def _demo_only(self) -> "AccountSessionRequest":
        if self.environment == "live":
            # Refused in the request itself: a live session is not something a
            # misconfigured caller can obtain by asking for it.
            raise ValueError(
                "environment must be 'demo': live MT5 accounts are locked in this build"
            )
        return self

    def public(self) -> dict[str, Any]:
        """Dashboard-safe view: masked login, no password."""

        return {
            "account_id": self.account_id,
            "login": _mask(self.login),
            "server": self.server,
            "environment": self.environment,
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
