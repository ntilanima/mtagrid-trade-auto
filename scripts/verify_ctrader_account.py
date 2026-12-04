#!/usr/bin/env python3
"""Prove one *registered* cTrader demo account works, read-only.

This is the operator's evidence step for M2: it opens the account's own session
from the encrypted credential store, reads what the broker publishes, prints a
masked summary and records the snapshot on the account.  It never places,
amends, closes or cancels anything, and it never prints a token.

Usage::

    python scripts/verify_ctrader_account.py --list
    python scripts/verify_ctrader_account.py --account <uuid>
    python scripts/verify_ctrader_account.py --account <uuid> --symbols
    python scripts/verify_ctrader_account.py --account <uuid> --json

Exit codes: 0 verified · 1 refused or failed · 2 not a cTrader account.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # allow running from anywhere
    sys.path.insert(0, str(ROOT))


def _list(accounts) -> int:
    if not accounts:
        print("No account is registered. Add one in Settings -> Account registry.")
        return 1
    print(f"{'id':<38} {'broker':<9} {'env':<5} {'status':<22} creds  name")
    for account in accounts:
        print(
            f"{account['id']:<38} {account['broker']:<9} {account['environment']:<5} "
            f"{account['status']:<22} "
            f"{'yes' if account['credentials']['present'] else 'no ':<6} {account['name']}"
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", help="registered account UUID")
    parser.add_argument("--list", action="store_true", help="list registered accounts")
    parser.add_argument("--symbols", action="store_true", help="also read symbol specifications")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    from app.accounts import AccountError, AccountService

    service = AccountService()
    if args.list or not args.account:
        return _list(service.list_accounts())

    try:
        account = service.get_account(args.account)
    except AccountError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 1

    if account["broker"] != "ctrader":
        print(
            f"{account['broker']} has no per-account session in this build (M3). "
            "No connection was attempted.",
            file=sys.stderr,
        )
        return 2

    result = service.verify_connection(args.account)
    payload = {"verification": result}

    if args.symbols and result.get("verified"):
        from app.accounts.session_service import AccountSessionService, SessionUnavailable

        try:
            payload["symbols"] = AccountSessionService().symbols(args.account)
        except (AccountError, SessionUnavailable) as exc:
            payload["symbols_error"] = getattr(exc, "code", type(exc).__name__)

    if args.json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        snapshot = result.get("snapshot") or {}
        print(f"account   {account['name']} ({account['id']})")
        print(f"broker    cTrader / {account['environment']}")
        print(f"status    {result.get('status')}  code={result.get('code')}")
        if snapshot:
            print(f"masked    {snapshot.get('account')}")
            print(
                f"money     balance={snapshot.get('balance')} "
                f"equity={snapshot.get('equity')} ({snapshot.get('equity_source')}) "
                f"used={snapshot.get('margin_used')} free={snapshot.get('margin_free')}"
            )
            print(
                f"book      positions={snapshot.get('positions_count')} "
                f"pending={snapshot.get('pending_orders_count')} "
                f"symbols={snapshot.get('symbols_count')} "
                f"captured={snapshot.get('captured_at')}"
            )
        for warning in result.get("warnings") or []:
            print(f"warning   {warning}")
        if not result.get("verified"):
            print(f"detail    {result.get('detail')}")
        if payload.get("symbols"):
            for row in payload["symbols"]["symbols"]:
                print(
                    f"symbol    {row['symbol']}: "
                    + (
                        f"id={row['symbol_id']} digits={row.get('digits')} "
                        f"lot={row.get('lot_size_cents')}"
                        if row.get("listed")
                        else row.get("detail", "not listed")
                    )
                )
        print("\nNo order was sent. This script only authenticates and reads.")

    return 0 if result.get("verified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
