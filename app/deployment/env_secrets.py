"""Admin-editable deployment secrets, with the authority keys refused by name.

Article 3.2 of the constitution says ``.env`` holds bootstrap and infrastructure
secrets. This module is the one place where an **admin** may rotate a subset of
them from the console, because rotating a Telegram token or a cTrader client
secret meant a shell session before.

Three rules make that safe, and they are enforced here rather than promised in a
tooltip:

* **A key that decides whether money may move is never writable from the browser.**
  ``LIVE_TRADING_ENABLED``, ``EXECUTION_LAYER_ENABLED``, ``EXECUTION_ENVIRONMENT``,
  ``LIVE_TRADING_ACKNOWLEDGEMENT``, ``API_AUTH_ENABLED``, ``APP_ENV``,
  ``MT5_LIVE_TRADING_ENABLED`` and ``CTRADER_IS_DEMO`` are refused with a stable
  code. So are the bootstrap roots — ``API_KEY``, ``AUTH_JWT_SECRET``,
  ``CREDENTIAL_ENCRYPTION_KEY`` and ``DATABASE_URL``: a browser session must not
  be able to mint its own machine authority or point the platform at another
  database.
* **A value is write-only.** The API answers with a fingerprint and a last-four
  hint, never the value.
* **A change is a file write, so it says `restart_required`.** Settings are read
  at import; nothing here pretends a running process picked the value up.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import Settings
from app.deployment.env_file import (
    EnvFileError,
    check_writable,
    read_values,
    rewrite_env,
)
from app.deployment.mt5_transport import env_path_for

MAX_VALUE_LENGTH = 512


class SecretRefused(RuntimeError):
    """The change has blockers; nothing was written."""

    code = "DEPLOYMENT_SECRET_REFUSED"

    def __init__(self, message: str, *, plan: dict | None = None) -> None:
        super().__init__(message)
        self.plan = plan or {}


@dataclass(frozen=True)
class SecretChange:
    """One key to set (an empty value clears it)."""

    key: str
    value: str = ""


def fingerprint(value: str) -> str:
    """A stable, non-reversible label — the same shape the MT5 panel uses."""

    text = (value or "").strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12] if text else ""


def _mask(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    return f"****{text[-4:]}" if len(text) > 4 else "****"


def _current(key: str, file_values: dict[str, str], settings_obj: Settings) -> str:
    """The value in effect, preferring the file an admin edits."""

    if key in file_values:
        return file_values[key]
    value = getattr(settings_obj, key.lower(), "")
    return getattr(value, "get_secret_value", lambda: value)() or ""


#: Secrets an admin may rotate here. Everything about them is infrastructure:
#: who the bot talks to, and who the broker thinks we are.
EDITABLE: dict[str, dict[str, Any]] = {
    "TELEGRAM_BOT_TOKEN": {
        "kind": "secret",
        "min_length": 16,
        "label": "Notification bot token",
        "help": "Bot Father token used for monitoring messages.",
    },
    "TELEGRAM_CHAT_ID": {
        "kind": "value",
        "pattern": r"^-?\d{1,20}$",
        "label": "Operator chat id",
        "help": "Numeric chat id that receives the operator channel.",
    },
    "TELEGRAM_ADMIN_CHAT_ID": {
        "kind": "value",
        "pattern": r"^-?\d{1,20}$",
        "label": "Admin chat id",
        "help": "The admin's own chat. Every message is also sent here when set.",
    },
    "AUTH_TELEGRAM_BOT_TOKEN": {
        "kind": "secret",
        "min_length": 16,
        "label": "Verification bot token",
        "help": "Bot used for sign-in codes; falls back to the notification bot.",
    },
    "CTRADER_CLIENT_ID": {
        "kind": "value",
        "pattern": r"^[A-Za-z0-9._-]{4,64}$",
        "label": "cTrader client id",
        "help": "OAuth application id from the cTrader Open API portal.",
    },
    "CTRADER_CLIENT_SECRET": {
        "kind": "secret",
        "min_length": 8,
        "label": "cTrader client secret",
        "help": "OAuth application secret. Rotating it invalidates the old one.",
    },
    "CTRADER_ACCESS_TOKEN": {
        "kind": "secret",
        "min_length": 8,
        "label": "cTrader access token",
        "help": "Bearer token for the account session; rotate before it expires.",
    },
    "CTRADER_REFRESH_TOKEN": {
        "kind": "secret",
        "min_length": 8,
        "label": "cTrader refresh token",
        "help": "Refresh token paired with the access token.",
    },
    "CTRADER_ACCOUNT_ID": {
        "kind": "value",
        "pattern": r"^\d{1,20}$",
        "label": "cTrader account id",
        "help": "Numeric ctidTraderAccountId of the demo account.",
    },
}

#: Refused on purpose, with the reason the console shows. These are the
#: conditions that decide whether real money can move (Article 1.1, 1.2) and the
#: roots that would let a browser session grant itself authority (Article 3.3).
PROTECTED: dict[str, str] = {
    "LIVE_TRADING_ENABLED": "one of the ten conditions that authorise real money",
    "EXECUTION_LAYER_ENABLED": "one of the ten conditions that authorise real money",
    "EXECUTION_ENVIRONMENT": "one of the ten conditions that authorise real money",
    "LIVE_TRADING_ACKNOWLEDGEMENT": "one of the ten conditions that authorise real money",
    "API_AUTH_ENABLED": "turning authentication off would make the API anonymous",
    "APP_ENV": "the production gate: it decides whether live trading is representable",
    "MT5_LIVE_TRADING_ENABLED": "broker-level live permission",
    "CTRADER_IS_DEMO": "broker-level environment declaration",
    "EXECUTION_ENABLED": "the retired research switch; refused everywhere",
    "API_KEY": "a browser session must not mint machine authority",
    "AUTH_JWT_SECRET": "a browser session must not mint its own signing key",
    "CREDENTIAL_ENCRYPTION_KEY": "the key that protects every stored credential",
    "DATABASE_URL": "pointing the platform at another database is a deployment act",
}


def posture(
    settings_obj: Settings | None = None, *, env_path: Path | None = None
) -> dict[str, Any]:
    """Every editable key with presence and fingerprint — never a value."""

    cfg = settings_obj or _settings()
    path = env_path or env_path_for(cfg)
    writable, why = check_writable(path)
    file_values = read_values(path)
    rows = []
    for key, spec in EDITABLE.items():
        current = _current(key, file_values, cfg)
        rows.append(
            {
                "key": key,
                "label": spec["label"],
                "help": spec["help"],
                "kind": spec["kind"],
                "configured": bool(current),
                "fingerprint": fingerprint(current),
                "masked": _mask(current),
                "in_file": key in file_values,
                "requires_restart": True,
            }
        )
    return {
        "env_file": str(path),
        "changeable_here": writable,
        "reason": why,
        "requires_role": "admin",
        "restart_required_after_change": True,
        "secrets": rows,
        "protected": [
            {"key": key, "reason": reason} for key, reason in sorted(PROTECTED.items())
        ],
        "note": (
            "Values are never returned. A change is written to the environment file "
            "through the same atomic, backed-up writer the CLI uses, and takes effect "
            "when the process restarts. Keys that decide whether live money can move "
            "are refused here by name."
        ),
    }


def _settings() -> Settings:
    """The process settings, imported late so this module stays import-cheap."""

    from app.config import settings as loaded

    return loaded


def preview(
    changes: list[SecretChange],
    *,
    settings_obj: Settings | None = None,
    env_path: Path | None = None,
) -> dict[str, Any]:
    """Validate a set of key changes and describe them. Writes nothing.

    The values are **not** in the answer: ``_plan`` keeps them in a second return
    so a response can never echo a secret back to the browser that typed it.
    """

    plan, _write = _plan(changes, settings_obj=settings_obj, env_path=env_path)
    return plan


def _plan(
    changes: list[SecretChange],
    *,
    settings_obj: Settings | None = None,
    env_path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """The validated plan and the ``KEY=value`` lines to write, kept apart."""

    cfg = settings_obj or _settings()
    path = env_path or env_path_for(cfg)
    writable, why = check_writable(path)
    file_values = read_values(path)
    blockers: list[str] = []
    plan_rows: dict[str, Any] = {}
    write: dict[str, str] = {}

    if not writable:
        blockers.append(f"this deployment cannot rewrite {path}: {why}")
    if not changes:
        blockers.append("no secret was named")

    for change in changes:
        key = (change.key or "").strip().upper()
        if key in PROTECTED:
            blockers.append(f"{key} is not editable from the console: {PROTECTED[key]}")
            plan_rows[key] = {"action": "refused", "reason": PROTECTED[key]}
            continue
        spec = EDITABLE.get(key)
        if spec is None:
            blockers.append(f"{key} is not a secret this console can change")
            plan_rows[key] = {"action": "refused", "reason": "not in the editable set"}
            continue

        value = (change.value or "").strip()
        if any(character in value for character in ("\n", "\r", "\x00")):
            blockers.append(f"{key} must be a single line")
            plan_rows[key] = {"action": "refused", "reason": "multi-line value"}
            continue
        if len(value) > MAX_VALUE_LENGTH:
            blockers.append(f"{key} is longer than {MAX_VALUE_LENGTH} characters")
            plan_rows[key] = {"action": "refused", "reason": "too long"}
            continue
        if value and spec["kind"] == "secret" and len(value) < spec["min_length"]:
            blockers.append(f"{key} looks too short for a secret (min {spec['min_length']})")
            plan_rows[key] = {"action": "refused", "reason": "too short"}
            continue
        if value and spec.get("pattern") and not re.match(spec["pattern"], value):
            blockers.append(f"{key} does not match the expected format")
            plan_rows[key] = {"action": "refused", "reason": "bad format"}
            continue

        previous = _current(key, file_values, cfg)
        write[key] = value
        plan_rows[key] = {
            "action": "clear" if not value else "set",
            "previous_fingerprint": fingerprint(previous),
            "next_fingerprint": fingerprint(value),
            "masked": _mask(value),
            "changed": fingerprint(previous) != fingerprint(value),
        }

    plan = {
        "ok": not blockers,
        "blockers": blockers,
        "changes": plan_rows,
        "env_file": str(path),
        "restart_required": True,
    }
    return plan, write


def apply(
    changes: list[SecretChange],
    *,
    settings_obj: Settings | None = None,
    env_path: Path | None = None,
    label: str = "console-secrets",
) -> dict[str, Any]:
    """Write the changes after validating them. Raises :class:`SecretRefused`."""

    plan, write = _plan(changes, settings_obj=settings_obj, env_path=env_path)
    if not plan["ok"]:
        raise SecretRefused(
            "the secret change has blockers; nothing was written", plan=plan
        )
    if not write:
        plan["applied"] = False
        plan["detail"] = "nothing to write"
        return plan
    try:
        result = rewrite_env(Path(plan["env_file"]), write, label=label)
    except EnvFileError as exc:
        plan["ok"] = False
        plan["blockers"] = [*plan["blockers"], str(exc)]
        raise SecretRefused(str(exc), plan=plan) from exc

    plan["applied"] = bool(result.changed)
    plan["backup"] = "" if result.backup is None else str(result.backup)
    plan["restart_required"] = bool(result.changed)
    plan["detail"] = (
        "written; the running process keeps the old values until it restarts"
        if result.changed
        else "the file already said this; nothing was written and no backup was made"
    )
    return plan
