"""Read-only cTrader connection endpoints.

There is deliberately **no** order route in this module.  It exposes:

* the cached account snapshot (a GET never opens a connection),
* an explicit ``POST /api/ctrader/account/sync`` that reads the demo account,
* ``POST /api/ctrader/verify`` that additionally fetches genuine trendbars
  through the separate market-data channel,
* ``GET /api/ctrader/readiness`` that reports every demo-execution gate
  without authorising anything.

No response contains a token, a client secret, a password or a full account
id: the account is always masked by the account transport.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.serializers import resolve_instrument
from app.broker.ctrader import CTraderReadOnlyProvider
from app.broker.ctrader_account import get_account_monitor, safe_error
from app.config import settings
from app.db.database import get_db
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.control import DatabaseExecutionControl
from app.market_data.quality import quality_report
from app.market_data.service import MarketDataService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ctrader", tags=["ctrader"])


class CTraderVerifyRequest(BaseModel):
    symbol: str = Field(default="EURUSD", max_length=16)
    timeframe: str = Field(default="H1", max_length=8)
    limit: int = Field(default=5, ge=1, le=100)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _kill_switch() -> dict:
    try:
        record = DatabaseExecutionControl().load()
    except Exception as exc:  # fail closed
        return {
            "available": False,
            "halted": True,
            "reason": "CONTROL_STATE_UNAVAILABLE",
            "detail": type(exc).__name__,
        }
    return {
        "available": True,
        "halted": record.halted,
        "reason": record.halt_reason,
    }


@router.get("")
def ctrader_status(db: Session = Depends(get_db)) -> dict:
    """Cached account state, feed state and execution authorisation."""

    return {
        "account": get_account_monitor().snapshot(),
        "market_data": MarketDataService(db, settings).health(),
        "execution": ExecutionAuthorisation.from_settings(settings).describe(),
        "generated_at": _now(),
    }


@router.get("/account")
def ctrader_account() -> dict:
    """The last verified snapshot; this GET never opens a connection."""

    return get_account_monitor().snapshot()


@router.post("/account/sync")
def ctrader_account_sync() -> dict:
    """Open the read-only account session and read trader + asset list."""

    return get_account_monitor().refresh()


@router.post("/verify")
def ctrader_verify(payload: CTraderVerifyRequest) -> dict:
    """Verify the demo account and a genuine trendbar read, independently."""

    symbol, timeframe = resolve_instrument(payload.symbol, payload.timeframe)
    monitor = get_account_monitor()
    account = monitor.refresh()

    market: dict
    try:
        if settings.market_data_provider != "ctrader":
            raise RuntimeError(
                "MARKET_DATA_PROVIDER is not 'ctrader'; no genuine feed is configured"
            )
        provider = CTraderReadOnlyProvider(settings)
    except Exception as exc:
        market = {
            "ok": False,
            "provider": settings.market_data_provider,
            "error": safe_error(exc, settings),
        }
    else:
        try:
            frame = provider.fetch_candles(
                symbol, timeframe, limit=int(payload.limit)
            )
            quality = quality_report(frame, timeframe)
            last_at = quality.get("end")
            age_minutes: float | None = None
            if last_at:
                last = datetime.fromisoformat(str(last_at))
                if last.tzinfo is None:
                    last = last.replace(tzinfo=timezone.utc)
                age_minutes = round(
                    (datetime.now(timezone.utc) - last).total_seconds() / 60.0, 1
                )
            limit_minutes = settings.max_bar_age_minutes(timeframe)
            market = {
                "ok": True,
                "provider": provider.name,
                "source": str(frame["source"].iloc[0]),
                "is_synthetic": False,
                "symbol": symbol,
                "timeframe": timeframe,
                "rows": int(len(frame)),
                "first_candle_at": quality.get("start"),
                "last_candle_at": last_at,
                "age_minutes": age_minutes,
                "max_age_minutes": limit_minutes,
                "fresh": bool(age_minutes is not None and age_minutes <= limit_minutes),
                "closed_candles_only": True,
                "quality": quality,
                "error": None,
            }
        except Exception as exc:
            market = {
                "ok": False,
                "provider": provider.name,
                "symbol": symbol,
                "timeframe": timeframe,
                "error": safe_error(exc, settings),
            }
        finally:
            provider.close()

    return {
        "account": account,
        "market_data": market,
        "execution_enabled": False,
        "orders_submitted": 0,
        "generated_at": _now(),
    }


@router.get("/readiness")
def ctrader_readiness() -> dict:
    """Every gate that must be true before a demo order could ever be sent.

    This is a report, not a switch.  ``ready`` is false in this build and no
    endpoint here can change that: the orders-scope approval, the execution
    flag and (when equity is unavailable) a verified equity value are all
    absent.
    """

    monitor = get_account_monitor()
    account = monitor.snapshot()
    authorisation = ExecutionAuthorisation.from_settings(settings)
    kill_switch = _kill_switch()
    risk_ok = (
        0 < settings.risk_per_trade_pct <= 1
        and 0 < settings.daily_loss_limit_pct <= 2
        and settings.max_positions_per_symbol >= 1
        and settings.min_reward_risk >= 1
        and settings.max_spread_pips > 0
    )
    gates = {
        "ctrader_is_demo": bool(settings.ctrader_is_demo),
        "api_approved": bool(settings.ctrader_api_approved),
        "orders_scope_approved": bool(settings.ctrader_execution_enabled),
        "execution_layer_enabled": bool(settings.execution_layer_enabled),
        "demo_environment": settings.execution_environment == "demo",
        "real_execution_backend": not bool(settings.ctrader_execution_simulated),
        "authorisation_permits_ctrader": authorisation.permits_broker("ctrader"),
        "account_verified": bool(account.get("verified")),
        "balance_verified": account.get("balance") is not None,
        "currency_verified": account.get("currency") is not None,
        "equity_verified": account.get("equity") is not None,
        "kill_switch_available": bool(kill_switch.get("available")),
        "kill_switch_released": not bool(kill_switch.get("halted")),
        "risk_limits_conservative": risk_ok,
    }
    reasons = [name for name, ok in gates.items() if not ok]
    return {
        "ready": not reasons,
        "gates": gates,
        "blocking": reasons,
        "account": account,
        "kill_switch": kill_switch,
        "risk": {
            "risk_per_trade_pct": settings.risk_per_trade_pct,
            "daily_loss_limit_pct": settings.daily_loss_limit_pct,
            "max_positions_per_symbol": settings.max_positions_per_symbol,
            "min_reward_risk": settings.min_reward_risk,
            "max_spread_pips": settings.max_spread_pips,
            "mandatory_stop_loss": True,
        },
        "notice": (
            "Demo execution is NOT authorised by this build. It requires a separate "
            "orders-scope approval, an explicit execution flag, a typed operator "
            "confirmation, an inactive kill switch and a verified equity value."
        ),
        "generated_at": _now(),
    }
