"""Switch the deployment-level MT5 transport, safely, from the console.

The transport is a process setting — `MT5_BRIDGE_URL` and `MT5_BRIDGE_TOKEN` —
because it is where **every** MT5 session connects, and the deployment decides
that, not an account. Changing it therefore cannot take effect in a running
process: the API edits the environment file, returns ``restart_required: true``,
and says so instead of pretending.

Guards, all blockers rather than warnings:

* the URL must be ``http(s)`` with a host, and no credentials/query/fragment;
* plain ``http`` is accepted only for loopback or a private address — a bearer
  token on the wire to a public host is refused;
* the token must be at least 16 characters (the bridge enforces the same);
* the environment file must be writable by this process, which a read-only
  container is not — the report says so and points at the CLI.

Setting a URL implies ``MT5_SIMULATED=false``: otherwise the legacy MT5 adapter
would keep using the simulator while the console claimed a gateway, which is the
kind of silent disagreement this repository treats as a defect.

This module never reads or writes a live-trading permission. The conjunction, the
per-account authorisation and the kill switch are untouched by a transport change.
"""

from __future__ import annotations

import hashlib
import ipaddress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from app.config import Settings
from app.deployment.env_file import (
    EnvFileError,
    check_writable,
    read_values,
    rewrite_env,
)

__all__ = [
    "MIN_TOKEN_LENGTH",
    "SIMULATED_KEY",
    "TOKEN_KEY",
    "TransportChange",
    "TransportRefused",
    "URL_KEY",
    "apply",
    "check_writable",
    "env_path_for",
    "fingerprint",
    "preview",
]

URL_KEY = "MT5_BRIDGE_URL"
TOKEN_KEY = "MT5_BRIDGE_TOKEN"
SIMULATED_KEY = "MT5_SIMULATED"
MIN_TOKEN_LENGTH = 16

_APPROVED_SCHEMES = ("http", "https")


class TransportRefused(RuntimeError):
    """The change has blockers; nothing was written."""

    code = "MT5_TRANSPORT_REFUSED"

    def __init__(self, message: str, *, plan: dict | None = None) -> None:
        super().__init__(message)
        self.plan = plan or {}


@dataclass(frozen=True)
class TransportChange:
    """What the operator asked for. ``clear`` removes the transport."""

    url: str = ""
    token: str = ""
    clear: bool = False


def _fingerprint(value: str) -> str:
    """A short, non-reversible label for a secret, for logs and audit rows."""

    text = (value or "").strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12] if text else ""


#: Public name for the fingerprint helper; the route and the audit row use it.
fingerprint = _fingerprint


def _mask(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    return f"****{text[-4:]}" if len(text) > 4 else "****"


def _private_host(host: str) -> bool:
    lowered = (host or "").strip().lower()
    if not lowered:
        return False
    if lowered == "localhost" or lowered.endswith((".local", ".internal", ".lan")):
        return True
    try:
        address = ipaddress.ip_address(lowered.strip("[]"))
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def env_path_for(settings: Settings) -> Path:
    """Where this deployment keeps its environment file."""

    return Path(settings.deployment_env_file or ".env")


def preview(
    change: TransportChange,
    *,
    settings: Settings,
    env_path: Path | None = None,
) -> dict:
    """Validate the change and describe it. Writes nothing."""

    path = env_path or env_path_for(settings)
    blockers: list[str] = []
    notes: list[str] = []
    url = (change.url or "").strip()
    token = (change.token or "").strip()

    previous_values = read_values(path)
    previous_url = previous_values.get(URL_KEY, settings.mt5_bridge_url or "").strip()
    previous_token = previous_values.get(TOKEN_KEY, "").strip() or (
        settings.mt5_bridge_token.get_secret_value().strip()
    )
    previous_simulated = (
        previous_values.get(SIMULATED_KEY, str(settings.mt5_simulated)).strip().lower()
        == "true"
    )

    if change.clear:
        changes = {URL_KEY: "", TOKEN_KEY: ""}
        next_url = ""
        next_simulated = previous_simulated
        notes.append(
            "with no bridge URL every MT5 session refuses with "
            "MT5_GATEWAY_NOT_CONFIGURED; only cTrader and paper remain usable"
        )
    else:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not url:
            blockers.append("MT5_BRIDGE_URL is required")
        elif parsed.scheme.lower() not in _APPROVED_SCHEMES:
            blockers.append("the URL must start with http:// or https://")
        elif not parsed.netloc or not host:
            blockers.append(
                "the URL must name a host, for example https://mt5.example.com"
            )
        elif parsed.username or parsed.password:
            blockers.append(
                "the URL must not carry credentials; the token is the credential"
            )
        elif parsed.query or parsed.fragment:
            blockers.append("the URL must not carry a query string or fragment")
        elif parsed.scheme.lower() == "http" and not _private_host(host):
            blockers.append(
                "plain http to a public host would put the bearer token on the "
                "wire; use https (or a loopback/private address)"
            )
        if not token:
            blockers.append(
                "MT5_BRIDGE_TOKEN is required; a URL without a token is half a "
                "transport"
            )
        elif len(token) < MIN_TOKEN_LENGTH:
            blockers.append(
                f"MT5_BRIDGE_TOKEN must be at least {MIN_TOKEN_LENGTH} characters"
            )
        changes = {URL_KEY: url, TOKEN_KEY: token, SIMULATED_KEY: "false"}
        next_url = url
        next_simulated = False
        notes.append(
            "MT5_SIMULATED is set to false: with it true the legacy adapter would "
            "keep using the simulator while this URL sat unused"
        )
        if host in {"127.0.0.1", "localhost", "::1"}:
            notes.append(
                "a loopback URL only works when the bridge runs on this host; "
                "point it at the gateway's address otherwise"
            )

    if not settings.mt5_enabled:
        notes.append(
            "MT5_ENABLED is false: per-account engines will use this transport, "
            "but the legacy single-account connector stays off"
        )

    writable, why = check_writable(path)
    if not writable:
        blockers.append(
            f"{path}: {why}. A read-only container cannot rewrite its own "
            "environment; run scripts/declare_live_transport.py on the host."
        )

    return {
        "ok": not blockers,
        "applies_to": "deployment-wide: every MT5 session and every MT5 engine",
        "env_file": str(path),
        "writable": writable,
        "writable_detail": why,
        "blockers": blockers,
        "notes": notes,
        "changes": {
            key: (_mask(value) if key == TOKEN_KEY else value)
            for key, value in changes.items()
        },
        "previous": {
            "url": previous_url,
            "token_fingerprint": _fingerprint(previous_token),
            "simulated": previous_simulated,
        },
        "next": {
            "url": next_url,
            "token_fingerprint": _fingerprint(token),
            "simulated": next_simulated,
        },
        "restart_required": not blockers,
        "engine_impact": (
            "a running engine keeps the endpoint it started with; restart it (or "
            "the API) for the change to apply"
        ),
        "applied": False,
        "backup": "",
    }


def apply(
    change: TransportChange,
    *,
    settings: Settings,
    env_path: Path | None = None,
    label: str = "mt5-transport",
) -> dict:
    """Write the change after validating it. Raises :class:`TransportRefused`."""

    plan = preview(change, settings=settings, env_path=env_path)
    if not plan["ok"]:
        raise TransportRefused(
            "the MT5 transport change has blockers; nothing was written", plan=plan
        )

    path = Path(plan["env_file"])
    url = (change.url or "").strip()
    token = (change.token or "").strip()
    changes = (
        {URL_KEY: "", TOKEN_KEY: ""}
        if change.clear
        else {URL_KEY: url, TOKEN_KEY: token, SIMULATED_KEY: "false"}
    )
    try:
        result = rewrite_env(path, changes, label=label)
    except EnvFileError as exc:
        plan["ok"] = False
        plan["blockers"] = [*plan["blockers"], str(exc)]
        raise TransportRefused(str(exc), plan=plan) from exc

    plan.update(
        {
            "applied": True,
            "written": result.changed,
            "backup": "" if result.backup is None else str(result.backup),
            "restart_required": True,
        }
    )
    if not result.changed:
        plan["notes"] = [
            *plan["notes"],
            "the file already said this; nothing was written and no backup was made",
        ]
    return plan
