#!/usr/bin/env python3
"""Read-only verification of the cTrader DEMO connection.

It opens two independent, read-only sessions:

1. the account channel (application auth -> demo account auth -> trader -> asset list),
2. the market-data channel (application auth -> demo account auth -> trendbars).

It cannot submit an order: neither session's payload allow-list contains an
order, close, cancel or funding message.  Output is dashboard-safe JSON:
balances are real but the account id is masked and no token is printed.

Run from the repository root:

    .venv/bin/python scripts/ctrader_demo_verify.py

Exit code 0 means both the account and the genuine feed were verified.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.broker.ctrader import CTraderReadOnlyProvider
from app.broker.ctrader_account import CTraderAccountMonitor
from app.config import settings


def _market_data() -> dict:
    provider = None
    try:
        provider = CTraderReadOnlyProvider(settings)
        frame = provider.fetch_candles(
            settings.default_symbol, settings.default_timeframe, limit=5
        )
        last = frame["timestamp"].max()
        if hasattr(last, "to_pydatetime"):
            last = last.to_pydatetime()
        age_minutes = round(
            (datetime.now(timezone.utc) - last).total_seconds() / 60.0, 1
        )
        return {
            "ok": True,
            "provider": provider.name,
            "source": str(frame["source"].iloc[0]),
            "symbol": settings.default_symbol,
            "timeframe": settings.default_timeframe,
            "rows": int(len(frame)),
            "first_candle_at": frame["timestamp"].min().isoformat(),
            "last_candle_at": last.isoformat(),
            "age_minutes": age_minutes,
            "closed_candles_only": True,
            "health": provider.health().to_dict(),
        }
    except Exception as exc:  # reported, never replaced with synthetic candles
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
        }
    finally:
        if provider is not None:
            provider.close()


def main() -> int:
    account = CTraderAccountMonitor(settings).refresh()
    market = _market_data()
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": settings.trading_mode,
        "execution": {
            "ctrader_execution_enabled": bool(settings.ctrader_execution_enabled),
            "ctrader_execution_simulated": bool(settings.ctrader_execution_simulated),
            "orders_submitted": 0,
        },
        "account": account,
        "market_data": market,
    }
    print(json.dumps(report, indent=2, default=str))
    return 0 if account.get("verified") and market.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
