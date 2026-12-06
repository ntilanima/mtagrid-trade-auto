#!/usr/bin/env python3
"""Declare (or withdraw) a **live broker transport** — safely and reversibly.

Two different things get called "going live", and only one of them is a
deployment switch:

* **A live account** is registered, authorised and run through its own broker
  session (registry → OAuth → authorisation → ``execution_mode=live``). Each
  session derives its host from the *account's* environment, so this path needs
  **no** change here. It is the recommended route, and it is what the console does.
* **A live deployment transport** points the *shared* adapters at a live broker
  (``CTRADER_IS_DEMO=false`` + live host, or ``MT5_ENVIRONMENT=live`` +
  ``MT5_LIVE_TRADING_ENABLED=true``). This script owns that switch, because it is
  the one that can be flipped into a broken state: the deployment cTrader adapter
  also serves market data, so declaring a live host while the stored token belongs
  to a demo account replaces a working feed with an authentication failure.

Usage (from the repository root, venv active):

    python scripts/declare_live_transport.py                    # report, both brokers
    python scripts/declare_live_transport.py --broker ctrader --probe
    python scripts/declare_live_transport.py --broker ctrader --apply
    python scripts/declare_live_transport.py --broker ctrader --revert

Exit codes: ``0`` the requested action is done (or the check passed), ``1`` a
precondition is missing — nothing is written. ``--apply`` refuses whenever a
blocker exists; there is no ``--force``, by design. The script never prints a
credential and never touches an order.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ENV_PATH = ROOT / ".env"
BACKUPS = ROOT / "backups"

CTRADER_LIVE = {"CTRADER_IS_DEMO": "false", "CTRADER_HOST": "live.ctraderapi.com"}
CTRADER_DEMO = {"CTRADER_IS_DEMO": "true", "CTRADER_HOST": "demo.ctraderapi.com"}
MT5_LIVE = {"MT5_ENVIRONMENT": "live", "MT5_LIVE_TRADING_ENABLED": "true"}
MT5_DEMO = {"MT5_ENVIRONMENT": "demo", "MT5_LIVE_TRADING_ENABLED": "false"}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def assess(config, broker: str) -> dict:
    """Static preconditions for declaring a live transport (no network, no writes).

    Returns ``{"ok", "blockers", "notes", "changes"}``. A blocker is something the
    operator must fix; a note is something the operator must know. No secret value
    is read into the result.
    """

    blockers: list[str] = []
    notes: list[str] = []

    if not config.live_trading_permitted:
        blockers.append(
            "the Article 1 conjunction is not satisfied: "
            + "; ".join(config.live_blocking_reasons)
        )

    if broker == "ctrader":
        changes = dict(CTRADER_LIVE)
        if not config.ctrader_execution_enabled:
            blockers.append("CTRADER_EXECUTION_ENABLED is false (orders scope not enabled)")
        if not config.ctrader_api_approved:
            blockers.append("CTRADER_API_APPROVED is false (application not approved)")
        if not config.ctrader_credentials_present:
            blockers.append("no deployment cTrader credentials (client id, secret, token)")
        if not str(config.ctrader_account_id or "").strip().isdigit():
            blockers.append("CTRADER_ACCOUNT_ID must be the numeric ctidTraderAccountId")
        expires = config.ctrader_token_expires_at
        if expires is not None:
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires <= datetime.now(timezone.utc):
                blockers.append(f"the stored cTrader token expired at {_iso(expires)}")
        notes.append(
            "the deployment cTrader adapter also serves market data: a live host "
            "with a demo token replaces a working feed with an authentication "
            "failure, which is why --apply needs --probe to prove the token is live"
        )
        notes.append(
            "a live *account* needs none of this: register it, complete OAuth against "
            "the live host, request its authorisation and set execution_mode=live"
        )
    else:
        changes = dict(MT5_LIVE)
        if not config.mt5_enabled:
            blockers.append("MT5_ENABLED is false (the connector is off)")
        if not str(config.mt5_bridge_url or "").strip():
            blockers.append("MT5_BRIDGE_URL is empty (no Windows gateway host)")
        if not config.mt5_bridge_token.get_secret_value().strip():
            blockers.append("MT5_BRIDGE_TOKEN is empty")
        notes.append(
            "the Windows host must run the gateway with MT5_BRIDGE_ALLOW_LIVE=true and "
            "its terminal logged into the live account (docs/MT5_BRIDGE.md)"
        )
        notes.append(
            "MT5_LIVE_TRADING_ENABLED also requires MT5_ENVIRONMENT=live and "
            "MT5_SIMULATED=false; --apply sets the former and the validator refuses "
            "the flag without the latter"
        )

    return {"ok": not blockers, "blockers": blockers, "notes": notes, "changes": changes}


def probe_ctrader_live(config) -> tuple[bool, str]:
    """Open a read session against the live host and prove the token is live.

    This is the one check that cannot be made offline: a demo token authenticates
    against the demo host and fails here. The session requests trader information
    and trendbars only — no order payload type exists in it — so the probe cannot
    place or modify a trade.
    """

    from app.accounts import AccountService

    service = AccountService()
    live_accounts = [
        row
        for row in service.list_accounts()
        if row["broker"] == "ctrader" and row["environment"] == "live"
    ]
    if live_accounts:
        row = live_accounts[0]
        if not row["credentials"]["present"]:
            return False, f"live cTrader account {row['name']!r} has no stored credentials"
        return _try_live_session(service.get_credentials(row["id"]), config, row["name"])

    deployment = {
        "client_id": config.ctrader_client_id,
        "client_secret": config.ctrader_client_secret.get_secret_value(),
        "access_token": config.ctrader_access_token.get_secret_value(),
        "refresh_token": config.ctrader_refresh_token.get_secret_value(),
        "account_id": str(config.ctrader_account_id or ""),
    }
    if not all(str(value or "").strip() for value in deployment.values()):
        return False, "no live cTrader credentials are stored (account or deployment)"
    return _try_live_session(deployment, config, "deployment credentials")


def _try_live_session(credentials: dict, config, label: str) -> tuple[bool, str]:
    from app.broker.ctrader_session import CTraderAccountSession

    session = None
    try:
        session = CTraderAccountSession(credentials, environment="live", config=config)
        snapshot = session.snapshot()
    except Exception as exc:  # noqa: BLE001 - a probe reports, it does not raise
        return False, (
            f"{label}: the live session was refused ({type(exc).__name__}: {exc}) — a "
            "demo token authenticates against the demo host and is rejected here; "
            "store a live token, or declare a live account instead"
        )
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001 - teardown is best effort
                pass
    if snapshot.environment != "live":
        return False, f"{label}: the broker reports environment {snapshot.environment!r}"
    return True, f"{label}: live session authenticated (account {snapshot.masked_account})"


def probe_mt5_live(config) -> tuple[bool, str]:
    """Reach the Windows gateway and read its health. It cannot place an order."""

    from app.broker.mt5_gateway import MT5GatewayClient, gateway_configured

    if not gateway_configured(config):
        return False, "the MT5 gateway is not configured (MT5_BRIDGE_URL/TOKEN)"
    client = MT5GatewayClient.from_settings(config)
    try:
        health = client.health()
    except Exception as exc:  # noqa: BLE001 - a probe reports, it does not raise
        return False, f"the MT5 gateway did not answer ({type(exc).__name__}: {exc})"
    return True, f"gateway healthy: {json.dumps(health, default=str)[:160]}"


def rewrite_env(path: Path, changes: dict[str, str], *, label: str) -> Path | None:
    """Set ``KEY=value`` lines in place, appending any that are missing.

    Writes through a temporary file and keeps a timestamped copy first, so a
    declaration is always reversible. Returns the backup path, or ``None`` when
    the file already said what was requested.
    """

    original = path.read_text(encoding="utf-8")
    seen: set[str] = set()
    out: list[str] = []
    for line in original.splitlines():
        stripped = line.strip()
        key = (
            stripped.split("=", 1)[0]
            if "=" in stripped and not stripped.startswith("#")
            else None
        )
        if key in changes:
            out.append(f"{key}={changes[key]}")
            seen.add(key)
        else:
            out.append(line)
    missing = {key: value for key, value in changes.items() if key not in seen}
    if missing:
        out.append("")
        out.append(f"# --- {label} (scripts/declare_live_transport.py) ---")
        out.extend(f"{key}={value}" for key, value in missing.items())

    updated = "\n".join(out).rstrip("\n") + "\n"
    if updated == original:
        return None

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup = BACKUPS / stamp / f".env.{label}"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)

    temporary = path.with_suffix(".env.new")
    temporary.write_text(updated, encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, path)
    return backup


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Declare or withdraw a live broker transport (checks first; refuses on any gap)"
    )
    parser.add_argument("--broker", default="both", choices=("ctrader", "mt5", "both"))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true", help="write the live declaration")
    action.add_argument("--revert", action="store_true", help="put the demo declaration back")
    parser.add_argument(
        "--probe",
        action="store_true",
        help="also open the live session / gateway (network) before declaring",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    from app.config import settings

    brokers = ("ctrader", "mt5") if args.broker == "both" else (args.broker,)
    report: dict[str, dict] = {}
    failed = False

    for broker in brokers:
        if args.revert:
            changes = dict(CTRADER_DEMO if broker == "ctrader" else MT5_DEMO)
            backup = rewrite_env(ENV_PATH, changes, label=f"revert-{broker}")
            report[broker] = {
                "action": "revert",
                "ok": True,
                "changes": changes,
                "backup": str(backup) if backup else None,
            }
            continue

        result = assess(settings, broker)
        if args.probe and result["ok"]:
            ok, detail = (
                probe_ctrader_live(settings) if broker == "ctrader" else probe_mt5_live(settings)
            )
            result["probe"] = {"ok": ok, "detail": detail}
            if not ok:
                result["ok"] = False
                result["blockers"] = [*result["blockers"], detail]
        report[broker] = {**result, "action": "apply" if args.apply else "check"}

        if not result["ok"]:
            failed = True
            continue
        if args.apply:
            if not args.probe:
                report[broker]["ok"] = False
                report[broker]["blockers"] = [
                    "--apply requires --probe: a live host is declared only after the "
                    "live session (cTrader) or gateway (MT5) has answered"
                ]
                failed = True
                continue
            backup = rewrite_env(ENV_PATH, result["changes"], label=f"live-{broker}")
            report[broker]["backup"] = str(backup) if backup else None

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        for broker, row in report.items():
            print(f"\n[{broker}] {row['action']}: {'OK' if row.get('ok', True) else 'REFUSED'}")
            for blocker in row.get("blockers", []):
                print(f"  blocker: {blocker}")
            for note in row.get("notes", []):
                print(f"  note:    {note}")
            if row.get("probe"):
                print(f"  probe:   {row['probe']['detail']}")
            if row.get("changes"):
                print("  changes: " + ", ".join(f"{k}={v}" for k, v in row["changes"].items()))
            if row.get("backup"):
                print(f"  backup:  {row['backup']}")
        if failed:
            print(
                "\nNothing was written. A live transport is declared only when every "
                "precondition holds; fix the blockers and re-run."
            )
        elif args.apply:
            print(
                "\nDeclared. Restart the process (or touch app/main.py) to apply, "
                "then re-run the suite."
            )
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
