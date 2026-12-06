#!/usr/bin/env python3
"""Read-only cTrader verification: config gates, health, real trendbars.

Usage (from the repository root, venv active):

    python scripts/verify_ctrader.py
    python scripts/verify_ctrader.py --symbol GBPUSD --timeframe M15 --limit 50
    python scripts/verify_ctrader.py --json

Exit codes: ``0`` every check passed, ``1`` a check failed (the reason is printed).

This script never writes to the database, never prints a token, and can only
reach the read-only transport: application auth (2100), account auth (2102) and
trendbars (2137). No order/position/funding payload type exists in the adapter,
so a failure here cannot place or modify a trade.

It builds the provider from the cTrader settings directly, so the connection can
be tested without changing what the application serves.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only cTrader connection check")
    parser.add_argument("--symbol", default="EURUSD", help="application symbol (default EURUSD)")
    parser.add_argument("--timeframe", default="H1", help="timeframe, e.g. M5/M15/H1/H4/D1")
    parser.add_argument("--limit", type=int, default=20, help="bars to fetch (1-5000)")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])

    from app.broker.ctrader import (
        CTraderError,
        CTraderNotAuthorised,
        CTraderReadOnlyProvider,
        CTraderTransportUnavailable,
    )
    from app.config import looks_like_live_host, settings
    from app.market_data.instruments import normalise_symbol, normalise_timeframe
    from app.market_data.quality import quality_report

    symbol = normalise_symbol(args.symbol)
    timeframe = normalise_timeframe(args.timeframe)
    limit = max(1, min(int(args.limit), 5000))

    report: dict = {
        "provider": settings.market_data_provider,
        "transport_kind": settings.ctrader_transport_kind,
        "ws_port": settings.ctrader_ws_port,
        "is_demo": settings.ctrader_is_demo,
        "environment": "demo" if settings.ctrader_is_demo else "live",
        "host": settings.ctrader_host,
        "api_approved": settings.ctrader_api_approved,
        "transport_enabled": settings.ctrader_transport_enabled,
        "credentials_present": settings.ctrader_credentials_present,
        "symbol": symbol,
        "timeframe": timeframe,
        "limit": limit,
        "symbol_id": settings.ctrader_symbol_map.get(symbol),
        "checks": {},
    }

    def finish(ok: bool, error: str | None = None) -> int:
        report["ok"] = ok
        if error:
            report["error"] = error
        if args.json:
            print(json.dumps(report, indent=2, default=str))
        elif not ok:
            print(f"FAILED: {error}")
        return 0 if ok else 1

    if not args.json:
        print("gates")
        print(f"  provider={report['provider']} transport={report['transport_kind']}:{report['ws_port']}")
        print(
            f"  environment={report['environment']} host={report['host']} "
            f"approved={report['api_approved']} "
            f"transport_enabled={report['transport_enabled']} creds={report['credentials_present']}"
        )

    # AM-2: a read places no order, so a live account is verified like a demo one
    # — the host/declaration agreement is what is checked, not the money
    # conjunction (which this script neither needs nor can satisfy).
    report["checks"]["host_matches_declaration"] = (
        looks_like_live_host(settings.ctrader_host) != settings.ctrader_is_demo
    )
    if not report["checks"]["host_matches_declaration"]:
        return finish(
            False,
            "CTRADER_HOST and CTRADER_IS_DEMO disagree: "
            f"host={settings.ctrader_host!r} is_demo={settings.ctrader_is_demo}",
        )
    if not settings.ctrader_credentials_present:
        return finish(False, "set CTRADER_CLIENT_ID, CTRADER_CLIENT_SECRET and CTRADER_ACCESS_TOKEN in .env")
    if not settings.ctrader_api_approved:
        return finish(False, "set CTRADER_API_APPROVED=true after Spotware/broker approval")
    if not settings.ctrader_transport_enabled:
        return finish(False, "set CTRADER_TRANSPORT_ENABLED=true to allow the read-only network session")
    if report["symbol_id"] is None:
        return finish(False, f"no CTRADER_SYMBOL_IDS entry for {symbol}; add e.g. {symbol}=1")

    try:
        provider = CTraderReadOnlyProvider(settings)
    except CTraderNotAuthorised as exc:
        return finish(False, str(exc))

    health = provider.health()
    report["health"] = health.to_dict()
    report["checks"]["health"] = True
    report["checks"]["token_valid"] = health.token_valid
    if not args.json:
        print("health")
        print(
            f"  name={health.name} simulated={health.simulated} "
            f"token_valid={health.token_valid} expires_in_s={health.token_expires_in_seconds}"
        )
    if health.token_valid is False:
        return finish(False, "access token is expired: refresh it and update CTRADER_TOKEN_EXPIRES_AT")

    try:
        frame = provider.fetch_candles(symbol, timeframe, limit=limit)
    except CTraderTransportUnavailable as exc:
        return finish(False, str(exc))
    except CTraderError as exc:
        return finish(False, f"{type(exc).__name__}: {exc}")

    quality = quality_report(frame, timeframe)
    report["rows"] = int(len(frame))
    report["source"] = str(frame["source"].iloc[0])
    report["is_synthetic"] = False
    report["quality"] = quality
    report["sample"] = json.loads(frame.tail(3).to_json(orient="records", date_format="iso"))
    report["checks"]["rows"] = report["rows"] > 0
    report["checks"]["source_is_real"] = report["source"] == "ctrader"
    report["checks"]["ohlc_valid"] = not quality.get("ohlc_errors")

    if not args.json:
        print("data")
        print(
            f"  {symbol} {timeframe}: rows={report['rows']} source={report['source']} "
            f"is_synthetic={report['is_synthetic']}"
        )
        print(
            f"  range {quality.get('start')} -> {quality.get('end')} "
            f"coverage={quality.get('coverage_pct')}%"
        )
        for row in report["sample"]:
            print(
                f"  {row['timestamp']}  O={row['open']} H={row['high']} "
                f"L={row['low']} C={row['close']} V={row['volume']}"
            )

    public = {name for name in dir(provider) if not name.startswith("_")}
    forbidden = sorted(
        name
        for name in public
        if callable(getattr(provider, name, None))
        and any(
            word in name.lower()
            for word in ("order", "place", "modify", "position", "fund", "deposit", "withdraw", "transfer")
        )
    )
    supports_orders = bool(getattr(provider, "SUPPORTS_ORDER_PLACEMENT", False))
    report["checks"]["no_order_capability"] = not forbidden and not supports_orders
    if not args.json:
        print("read-only surface")
        print(f"  order-like methods: {forbidden or 'none'}")
        print(f"  SUPPORTS_ORDER_PLACEMENT={supports_orders}")

    transport = getattr(provider, "_transport", None)
    if transport is not None:
        report["requests_sent"] = getattr(transport, "requests_sent", None)
        report["connects"] = getattr(transport, "connects", None)
        transport.close()

    ok = all(report["checks"].values())
    if not ok:
        failed = [name for name, passed in report["checks"].items() if not passed]
        return finish(False, f"failed checks: {failed}")
    if not args.json:
        print("\nALL CHECKS PASSED (read-only: no order was sent or could be sent)")
    return finish(True)


if __name__ == "__main__":
    raise SystemExit(main())

