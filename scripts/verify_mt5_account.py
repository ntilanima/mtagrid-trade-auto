#!/usr/bin/env python3
"""Prove one *registered* MT5 demo account works, read-only.

This is the operator's evidence step for the MT5 milestone.  It opens the
account's own session from the encrypted credential store, verifies that the
account is a demo account, reads what the broker publishes, and prints a masked
summary.  It never places, amends, closes or cancels anything.

Usage::

    python scripts/verify_mt5_account.py --list
    python scripts/verify_mt5_account.py --account <uuid>
    python scripts/verify_mt5_account.py --account <uuid> --symbol EURUSD --timeframe H1
    python scripts/verify_mt5_account.py --account <uuid> --json

Exit codes: 0 verified · 1 refused or failed · 2 not an MT5 account.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # allow running from anywhere
    sys.path.insert(0, str(ROOT))


def _list(accounts) -> int:  # noqa: ANN001
    if not accounts:
        print("No MT5 account is registered. Add one in Settings -> Account registry.")
        return 1
    print(f"{'id':<38} {'env':<5} {'status':<22} creds  name")
    for account in accounts:
        print(
            f"{account['id']:<38} {account['environment']:<5} "
            f"{account['status']:<22} "
            f"{'yes' if account['credentials']['present'] else 'no ':<6} {account['name']}"
        )
    return 0


def _emit(report: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, indent=2, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", help="registered MT5 account UUID")
    parser.add_argument("--list", action="store_true", help="list registered accounts")
    parser.add_argument("--symbol", default="", help="also read one symbol (e.g. EURUSD)")
    parser.add_argument("--timeframe", default="H1", help="candle timeframe (default H1)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    from app.accounts import AccountService
    from app.accounts.session_service import AccountSessionService
    from app.broker.mt5_connection import MT5ConnectionManager
    from app.config import settings

    service = AccountService()
    if args.list or not args.account:
        return _list([a for a in service.list_accounts() if a["broker"] == "mt5"])

    account = service.get_account(args.account)
    if account["broker"] != "mt5":
        print(f"Account {account['id']} is {account['broker']}, not mt5.")
        return 2

    manager = MT5ConnectionManager(settings)
    report: dict = {
        "account_id": account["id"],
        "name": account["name"],
        "broker": account["broker"],
        "environment": account["environment"],
        "checks": {},
    }

    refusal = manager.refusal()
    report["checks"]["connector_permitted"] = not refusal
    if refusal:
        report["refusal"] = refusal
        _emit(report, args.json)
        if not args.json:
            print(f"REFUSED: {refusal}")
            print(
                "Set MT5_ENABLED=true and MT5_ENVIRONMENT=demo in .env, then run "
                "again. Nothing has been contacted."
            )
        return 1

    if not account["credentials"]["present"]:

        report["checks"]["credentials_present"] = False
        _emit(report, args.json)
        if not args.json:
            print("REFUSED: no credentials are stored for this account.")
            print("Store login, password and server in Settings -> Account registry.")
        return 1
    report["checks"]["credentials_present"] = True
    return _verify(account, manager, service, AccountSessionService, report, args)


def _verify(  # noqa: ANN001, PLR0913 - one report, one place
    account: dict,
    manager,  # noqa: ANN001
    service,  # noqa: ANN001
    session_service: type,
    report: dict,
    args: argparse.Namespace,
) -> int:
    """Connect, verify, read, and print.  Never writes anything to the broker."""

    credentials = {
        key: value
        for key, value in service.get_credentials(account["id"]).items()
        if key in ("login", "password", "server")
    }
    symbols = [str(item).upper() for item in account.get("symbols") or []]
    try:
        manager.connect(account["id"], credentials=credentials, symbols=symbols or None)
    except Exception as exc:  # noqa: BLE001 - the reason *is* the report
        report["checks"]["connected"] = False
        report["error"] = str(exc)
        report["state"] = str(getattr(exc, "state", ""))
        report["code"] = str(getattr(exc, "code", ""))
        _emit(report, args.json)
        if not args.json:
            print(f"FAILED: {exc}")
            print(f"state={report['state']} code={report['code']}")
            print("No order was sent. This script only authenticates and reads.")
        return 1

    link = manager.link(account["id"])
    report["checks"]["demo_verified"] = bool(link.verified_demo)
    report["state"] = link.state
    report["server"] = link.server
    report["login"] = link.login_masked

    sessions = session_service(accounts=service)
    try:
        snapshot = sessions.snapshot(account["id"])
        report["masked_account"] = snapshot.get("account")
        report["money"] = {
            "balance": snapshot.get("balance"),
            "equity": snapshot.get("equity"),
            "margin_used": snapshot.get("margin_used"),
            "margin_free": snapshot.get("margin_free"),
            "currency": snapshot.get("currency"),
        }
        report["book"] = {
            "positions": snapshot.get("positions_count"),
            "pending": snapshot.get("pending_orders_count"),
            "symbols": snapshot.get("symbols_count"),
        }
        report["checks"]["account_read"] = True
    except Exception as exc:  # noqa: BLE001
        report["checks"]["account_read"] = False
        report["account_error"] = str(exc)

    if args.symbol:
        try:
            client = manager.client_for(account["id"])
            report["tick"] = client.quote(account["id"], args.symbol.upper())
            report["checks"]["tick_read"] = True
        except Exception as exc:  # noqa: BLE001
            report["checks"]["tick_read"] = False
            report["tick_error"] = str(exc)
        try:
            report["candles"] = sessions.candles(
                account["id"], args.symbol.upper(), args.timeframe, 5
            )
            report["checks"]["candles_read"] = True
        except Exception as exc:  # noqa: BLE001
            report["checks"]["candles_read"] = False
            report["candles_error"] = str(exc)

    try:
        manager.disconnect(account["id"])
    except Exception:  # noqa: BLE001 - teardown is best effort
        pass

    ok = all(report["checks"].values())
    _emit(report, args.json)
    if not args.json:
        money = report.get("money") or {}
        book = report.get("book") or {}
        print(f"account   {account['name']} ({account['id']})")
        print(f"broker    {account['broker']} / {account['environment']}")
        print(
            f"state     {report.get('state')} login={report.get('login')} "
            f"server={report.get('server')}"
        )
        print(
            f"money     balance={money.get('balance')} equity={money.get('equity')} "
            f"used={money.get('margin_used')} free={money.get('margin_free')}"
        )
        print(
            f"book      positions={book.get('positions')} "
            f"pending={book.get('pending')} symbols={book.get('symbols')}"
        )
        if args.symbol:
            tick = report.get("tick") or {}
            rows = (report.get("candles") or {}).get("candles") or []
            print(
                f"tick      {args.symbol.upper()} bid={tick.get('bid')} "
                f"ask={tick.get('ask')} time={tick.get('time')}"
            )
            print(f"candles   {len(rows)} bar(s) at {args.timeframe.upper()}")
        print()
        print("No order was sent. This script only authenticates and reads.")
        print("ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED - see the fields above")
    return 0 if ok else 1

if __name__ == '__main__':
    raise SystemExit(main())

if __name__ == '__main__':
    raise SystemExit(main())
