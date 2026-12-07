"""Market-data endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.schemas import SyncRequest
from app.api.serializers import frame_records, resolve_instrument
from app.config import settings
from app.db.bootstrap import DEFAULT_STRATEGY_KEY
from app.db.database import get_db
from app.market_data.base import DataSourceConflict, ProviderError
from app.market_data.instruments import INSTRUMENTS, SUPPORTED_SYMBOLS, SUPPORTED_TIMEFRAMES
from app.market_data.service import MarketDataError, MarketDataService
from app.safety import safety_status

router = APIRouter(prefix="/api", tags=["market-data"])


@router.get("/meta")
def meta() -> dict:
    return {
        "app": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
        "safety": safety_status(settings),
        "symbols": list(SUPPORTED_SYMBOLS),
        "timeframes": list(SUPPORTED_TIMEFRAMES),
        #: Per-instrument metadata, so no consumer guesses a price format from the
        #: letters in the ticker. Gold is two decimals at 0.10 a pip and 100
        #: ounces a lot; a yen pair is three decimals at 0.01 and 100,000 — a
        #: console that inferred "contains JPY" got gold wrong on every cell.
        "instruments": [
            {
                "symbol": item.symbol,
                "base": item.base,
                "quote": item.quote,
                "digits": item.digits,
                "pip_size": item.pip_size,
                "contract_size": item.contract_size,
            }
            for item in INSTRUMENTS.values()
        ],
        "default_symbol": settings.default_symbol,
        "default_timeframe": settings.default_timeframe,
        "provider": settings.market_data_provider,
        #: The registry default, not a literal: this line was the fourth copy of a key
        #: that must agree with ``app.db.bootstrap`` and ``Account.strategy_key``.
        "strategy": DEFAULT_STRATEGY_KEY,
        #: The console asks "does this deployment have a user login?" before it
        #: draws one. Reported here so a login screen is never guessed at from a
        #: 401, and never offered by a deployment that cannot verify a password.
        "auth": {
            "api_key_required": bool(settings.api_auth_enabled),
            "users_enabled": bool(settings.auth_users_enabled),
            "user_login_available": bool(settings.user_login_available),
        },
        "account_currency": settings.account_currency,
        "account": {
            "currency": settings.account_currency,
            "paper_starting_balance": settings.paper_starting_balance,
            "backtest_starting_balance": settings.resolved_backtest_starting_balance,
            "backtest_starting_balance_source": (
                "config:BACKTEST_STARTING_BALANCE"
                if settings.backtest_starting_balance is not None
                else "config:ACCOUNT_BALANCE"
            ),
            "risk_per_trade_pct": settings.risk_per_trade_pct,
            "risk_budget_per_trade": settings.risk_budget_per_trade,
        },
        "disclaimer": (
            "Research and paper-trading platform. Simulated results only; "
            "nothing here is financial advice."
        ),
    }


@router.get("/candles")
def candles(
    symbol: str = Query(default="EURUSD"),
    timeframe: str = Query(default="H1"),
    limit: int = Query(default=300, ge=10, le=5000),
    db: Session = Depends(get_db),
) -> dict:
    symbol, timeframe = resolve_instrument(symbol, timeframe)
    service = MarketDataService(db, settings)
    try:
        bundle = service.get_candles(symbol, timeframe, limit=limit)
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return {
        **bundle.meta(),
        "candles": frame_records(bundle.frame.tail(limit)),
    }


@router.post("/market-data/sync")
def sync_market_data(payload: SyncRequest, db: Session = Depends(get_db)) -> dict:
    symbol, timeframe = resolve_instrument(payload.symbol, payload.timeframe)
    service = MarketDataService(db, settings)
    try:
        inserted, updated, quality = service.sync(symbol, timeframe, limit=payload.limit)
    except (ProviderError, DataSourceConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "inserted": inserted,
        "updated": updated,
        "quality": quality,
        "provider": service.provider.name,
        "is_synthetic": service.provider.is_synthetic,
        "replaced_synthetic": bool(service.last_sync_info.get("replaced_synthetic")),
        "removed_synthetic_rows": int(service.last_sync_info.get("removed") or 0),
    }


@router.get("/market-data/health")
def market_data_health(db: Session = Depends(get_db)) -> dict:
    service = MarketDataService(db, settings)
    return service.health()


@router.get("/market-data/quality")
def data_quality(
    symbol: str = Query(default="EURUSD"),
    timeframe: str = Query(default="H1"),
    limit: int = Query(default=500, ge=50, le=5000),
    db: Session = Depends(get_db),
) -> dict:
    symbol, timeframe = resolve_instrument(symbol, timeframe)
    service = MarketDataService(db, settings)
    try:
        bundle = service.get_candles(symbol, timeframe, limit=limit)
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "source": bundle.source,
        "is_synthetic": bundle.is_synthetic,
        "quality": bundle.quality,
    }
