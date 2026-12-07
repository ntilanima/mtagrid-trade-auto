"""Research endpoints: scans, indicators, backtests and reports."""

from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.schemas import BacktestRequest, ScanRequest, SweepRequest, WalkForwardRequest
from app.accounts import AccountError
from app.api.serializers import iso, resolve_instrument, signal_payload
from app.market_data.account_feed import account_bundle
from app.backtest.engine import BacktestError, run_backtest
from app.backtest.sweep import SweepError, run_parameter_sweep, run_walk_forward
from app.config import settings
from app.db.database import get_db
from app.db.models import BacktestRun, BacktestTrade, PaperAccount, SignalRecord
from app.market_data.account_feed import bundle_for
from app.market_data.service import MarketDataError, MarketDataService
from app.market_data.synthetic import generate_synthetic_candles
from app.risk.gate import STATUS_BLOCKED as BLOCKED
from app.risk.gate import STATUS_NO_SIGNAL as NO_SIGNAL
from app.indicators.technical import SR_LOOKBACK
from app.market_data.instruments import get_instrument
from app.services.analysis import AnalysisService, indicator_snapshot
from app.strategies import STRATEGIES, get_strategy
from app.strategies.registry import StrategyError

router = APIRouter(prefix="/api", tags=["research"])

#: Bars of indicator series returned for charting. The route also reports how
#: many it returned, so a consumer never has to guess which number is which.
SERIES_TAIL = 200


@router.post("/analysis/scan")
def scan(payload: ScanRequest, db: Session = Depends(get_db)) -> dict:
    try:
        timeframe = payload.timeframe
        service = AnalysisService(db, settings, account_id=payload.account_id)
        results = service.scan_many(timeframe, payload.symbols, limit=payload.limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return {
        "timeframe": timeframe,
        "scanned": len(results),
        "signals": sum(1 for item in results if item["signal"] is not None),
        #: A row with no data has no risk verdict — counting it as "approved"
        #: would be worse than not counting it at all, so the failed rows are
        #: named separately and never folded into a gate statistic.
        "approved": sum(1 for item in results if (item.get("risk") or {}).get("approved")),
        "no_signal": sum(
            1 for item in results if (item.get("risk") or {}).get("status") == NO_SIGNAL
        ),
        "blocked": sum(
            1 for item in results if (item.get("risk") or {}).get("status") == BLOCKED
        ),
        "failed": sum(1 for item in results if item.get("error")),
        "results": results,
        "execution": "NONE (research/paper only)",
        "label": "PAPER",
    }


@router.get("/scan")
def legacy_scan(db: Session = Depends(get_db)) -> dict:
    """Backwards-compatible alias for the original starter endpoint."""

    service = AnalysisService(db, settings)
    try:
        result = service.scan(settings.default_symbol, settings.default_timeframe, limit=400)
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "source": result["data"]["source"],
        "is_synthetic": result["data"]["is_synthetic"],
        "symbol": result["symbol"],
        "timeframe": result["timeframe"],
        "signal": result["signal"],
        "risk": result["risk"],
        "execution": "DISABLED - NO ORDERS CAN BE PLACED",
    }


@router.get("/analysis/indicators")
def indicators(
    symbol: str = Query(default="EURUSD"),
    timeframe: str = Query(default="H1"),
    limit: int = Query(default=300, ge=60, le=5000),
    account_id: str | None = Query(
        default=None,
        description=(
            "Read bars through this account's own broker session instead of the "
            "shared stored series. Opens a data session; places nothing."
        ),
    ),
    db: Session = Depends(get_db),
) -> dict:
    symbol, timeframe = resolve_instrument(symbol, timeframe)
    try:
        bundle = bundle_for(db, settings, symbol, timeframe, limit, account_id=account_id)
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    strategy = get_strategy()
    prepared = strategy.prepare(bundle.frame)
    tail = prepared.tail(SERIES_TAIL)
    series = [
        {
            "timestamp": row.timestamp.isoformat(),
            # A candlestick chart needs the full bar.  Emitting only ``close``
            # left the chart with no high/low to scale, so nothing was drawn.
            "open": round(float(row.open), 6),
            "high": round(float(row.high), 6),
            "low": round(float(row.low), 6),
            "close": round(float(row.close), 6),
            "ema20": None if row.ema20 != row.ema20 else round(float(row.ema20), 6),
            "ema50": None if row.ema50 != row.ema50 else round(float(row.ema50), 6),
            "ema200": None if row.ema200 != row.ema200 else round(float(row.ema200), 6),
            "rsi14": None if row.rsi14 != row.rsi14 else round(float(row.rsi14), 2),
            "macd_hist": None if row.macd_hist != row.macd_hist else round(float(row.macd_hist), 6),
        }
        for row in tail.itertuples(index=False)
    ]
    snapshot = indicator_snapshot(prepared)
    close = snapshot.get("close")
    spec = get_instrument(symbol)

    def level(price_value: float | None, kind: str) -> dict:
        """A level with its basis and distance, never a trade instruction.

        The console used to draw these as STOP and TARGET, which they are not:
        a swing pivot says where price turned before, not where an order should
        end.
        """

        basis = (
            f"nearest confirmed swing pivot {kind} "
            f"({SR_LOOKBACK}-bar window, confirmed {SR_LOOKBACK} bars later)"
        )
        if price_value is None or not close:
            return {"price": None, "basis": basis, "distance": None,
                    "distance_pct": None, "pips": None, "side": None}
        distance = round(float(price_value) - float(close), 6)
        return {
            "price": round(float(price_value), 6),
            "basis": basis,
            "distance": distance,
            "distance_pct": round(distance / float(close) * 100.0, 3),
            "pips": (
                round(abs(distance) / spec.pip_size, 1) if spec.pip_size else None
            ),
            "side": "below" if distance < 0 else "above",
        }

    return {
        **bundle.meta(),
        "indicators": snapshot,
        #: The bar the snapshot was taken from; a tile with no as-of is
        #: indistinguishable from a stale one.
        "indicator_as_of": snapshot.get("bar_time"),
        "levels": {
            "support": level(snapshot.get("support"), "low"),
            "resistance": level(snapshot.get("resistance"), "high"),
        },
        "series": series,
        "series_returned": len(series),
        "series_limit": SERIES_TAIL,
        #: Read-only by construction: this route has no side, size or price
        #: parameter, so the flags can be asserted rather than assumed.
        "read_only": True,
        "advisory_only": True,
        "can_trade": False,
    }


@router.get("/signals")
def list_signals(
    symbol: str | None = Query(default=None),
    timeframe: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> dict:
    stmt = select(SignalRecord).order_by(SignalRecord.created_at.desc()).limit(limit)
    if symbol:
        stmt = stmt.where(SignalRecord.symbol == symbol.upper())
    if timeframe:
        stmt = stmt.where(SignalRecord.timeframe == timeframe.upper())
    records = db.execute(stmt).scalars().all()
    return {
        "count": len(records),
        "signals": [signal_payload(record) for record in records],
        "execution": "NONE (research/paper only)",
    }


def _persist_backtest(db: Session, result, payload: BacktestRequest) -> BacktestRun:
    run = BacktestRun(
        strategy=result.strategy,
        symbol=result.symbol,
        timeframe=result.timeframe,
        data_source=result.data_source,
        bars=result.bars,
        starting_balance=result.starting_balance,
        spread_pips=result.params["spread_pips"],
        commission_per_lot=result.params["commission_per_lot"],
        params=result.params,
        metrics=result.metrics,
        equity_curve=result.equity_curve,
        status="COMPLETED",
    )
    db.add(run)
    db.flush()
    for trade in result.trades:
        db.add(
            BacktestTrade(
                run_id=run.id,
                direction=trade.direction,
                entry_time=trade.entry_time,
                exit_time=trade.exit_time,
                entry_price=trade.entry_price,
                exit_price=trade.exit_price,
                stop_price=trade.stop_price,
                target_price=trade.target_price,
                lots=trade.lots,
                pnl=trade.pnl,
                r_multiple=trade.r_multiple,
                fees=trade.fees,
                exit_reason=trade.exit_reason,
                label=trade.label,
            )
        )
    db.commit()
    return run


def _run_payload(run: BacktestRun, include_trades: bool = True) -> dict:
    params = run.params or {}
    payload = {
        "id": run.id,
        "strategy": run.strategy,
        "symbol": run.symbol,
        "timeframe": run.timeframe,
        "data_source": run.data_source,
        "bars": run.bars,
        "starting_balance": run.starting_balance,
        "starting_balance_source": params.get("starting_balance_source", "config"),
        "spread_pips": run.spread_pips,
        "commission_per_lot": run.commission_per_lot,
        "params": run.params,
        "metrics": run.metrics,
        "equity_curve": run.equity_curve,
        "status": run.status,
        "created_at": iso(run.created_at),
        "paper_account_modified": False,
        "ledger": "backtest_runs/backtest_trades (simulated research)",
        "label": "PAPER_BACKTEST",
    }
    if include_trades:
        payload["trades"] = [
            {
                "direction": trade.direction,
                "entry_time": iso(trade.entry_time),
                "exit_time": iso(trade.exit_time),
                "entry_price": trade.entry_price,
                "exit_price": trade.exit_price,
                "stop_price": trade.stop_price,
                "target_price": trade.target_price,
                "lots": trade.lots,
                "pnl": trade.pnl,
                "r_multiple": trade.r_multiple,
                "fees": trade.fees,
                "exit_reason": trade.exit_reason,
                "label": trade.label,
            }
            for trade in run.trades
        ]
    return payload


@router.post("/backtests")
def create_backtest(payload: BacktestRequest, db: Session = Depends(get_db)) -> dict:
    symbol, timeframe = resolve_instrument(payload.symbol, payload.timeframe)
    try:
        strategy = get_strategy(payload.strategy)
    except StrategyError as exc:
        # 400 with a stable code: an unknown strategy is a bad request, not a crash.
        raise HTTPException(
            status_code=400, detail={"code": exc.code, "message": str(exc)}
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    #: The data source is part of the run's identity, so it is explicit rather than whatever
    #: the deployment happens to be pointed at.
    #: * ``deployment`` — follow the configured provider (unchanged behaviour);
    #: * ``broker``     — genuine bars or nothing: refuse rather than substitute synthetic;
    #: * ``synthetic``  — generate the series here, so stored genuine bars can never be served
    #:                    for a run labelled synthetic (``get_candles`` reads storage first).
    source = (payload.source or "deployment").strip().lower()
    account_id = (payload.account_id or "").strip() or None
    try:
        if account_id:
            #: An account's own feed, read through its session: this is what "MT5" or
            #: "cTrader" means as a backtest source, and it can differ from the shared series.
            bundle = account_bundle(db, settings, account_id, symbol, timeframe, limit=payload.limit)
            frame = bundle.frame
        elif source == "synthetic":
            frame = generate_synthetic_candles(
                symbol, timeframe, limit=payload.limit, source="synthetic"
            )
        else:
            service = MarketDataService(db, settings)
            if source == "broker" and service.provider.is_synthetic:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "NO_GENUINE_SOURCE",
                        "message": (
                            "this deployment has no genuine market-data provider; a "
                            "broker-only backtest cannot be run on simulated bars"
                        ),
                    },
                )
            bundle = service.get_candles(symbol, timeframe, limit=payload.limit)
            if source == "broker" and bundle.is_synthetic:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "NO_GENUINE_SOURCE",
                        "message": (
                            f"only simulated bars are available for {symbol} {timeframe}; "
                            "refusing rather than labelling them as broker data"
                        ),
                    },
                )
            frame = bundle.frame
        result = run_backtest(
            frame,
            strategy,
            settings,
            symbol=symbol,
            timeframe=timeframe,
            starting_balance=payload.starting_balance,
            spread_pips=payload.spread_pips,
            commission_per_lot=payload.commission_per_lot,
        )
    except AccountError as exc:
        raise HTTPException(
            status_code=getattr(exc, "status_code", 400),
            detail={"code": getattr(exc, "code", "ACCOUNT_ERROR"), "message": str(exc)},
        ) from exc
    except MarketDataError as exc:
        if account_id:
            #: The account exists but cannot supply bars (no session, no candles): a state
            #: the operator can fix, so 409 with the reason rather than a server error.
            raise HTTPException(
                status_code=409,
                detail={"code": "ACCOUNT_SOURCE_UNAVAILABLE", "message": str(exc)},
            ) from exc
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except BacktestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    run = _persist_backtest(db, result, payload)
    response = result.to_dict()
    response["id"] = run.id
    response["created_at"] = iso(run.created_at)
    response["strategy_options"] = sorted(STRATEGIES)
    try:
        from app.observability.notifications import notify_async

        notify_async(
            "backtest_completed",
            f"backtest finished: {payload.strategy} {symbol} {timeframe} "
            f"({result.total_trades} trades)",
            symbol=symbol,
            timeframe=timeframe,
            strategy=payload.strategy,
            trades=result.total_trades,
            run_id=run.id,
        )
    except Exception:  # noqa: BLE001 - a backtest is not a notification
        pass
    return response


@router.post("/backtests/sweep")
def parameter_sweep(payload: SweepRequest, db: Session = Depends(get_db)) -> dict:
    """Backtest a grid of strategy parameters and rank the in-sample results."""

    symbol, timeframe = resolve_instrument(payload.symbol, payload.timeframe)
    service = MarketDataService(db, settings)
    try:
        bundle = service.get_candles(symbol, timeframe, limit=payload.limit)
        report = run_parameter_sweep(
            bundle.frame,
            settings,
            symbol=symbol,
            timeframe=timeframe,
            grid=payload.parameters,
            max_combinations=payload.max_combinations,
            min_trades=payload.min_trades,
            strategy_name=payload.strategy,
            starting_balance=payload.starting_balance,
            spread_pips=payload.spread_pips,
            commission_per_lot=payload.commission_per_lot,
        )
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except SweepError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except BacktestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    report["data"] = bundle.meta()
    return report


@router.post("/backtests/walk-forward")
def walk_forward(payload: WalkForwardRequest, db: Session = Depends(get_db)) -> dict:
    """Select parameters in-sample and evaluate them on later, untouched bars."""

    symbol, timeframe = resolve_instrument(payload.symbol, payload.timeframe)
    service = MarketDataService(db, settings)
    try:
        bundle = service.get_candles(symbol, timeframe, limit=payload.limit)
        report = run_walk_forward(
            bundle.frame,
            settings,
            symbol=symbol,
            timeframe=timeframe,
            grid=payload.parameters,
            max_combinations=payload.max_combinations,
            min_trades=payload.min_trades,
            train_bars=payload.train_bars,
            test_bars=payload.test_bars,
            step_bars=payload.step_bars,
            strategy_name=payload.strategy,
            starting_balance=payload.starting_balance,
            spread_pips=payload.spread_pips,
            commission_per_lot=payload.commission_per_lot,
        )
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except SweepError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except BacktestError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    report["data"] = bundle.meta()
    return report


@router.get("/backtests")
def list_backtests(
    limit: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    runs = db.execute(
        select(BacktestRun).order_by(BacktestRun.created_at.desc()).limit(limit)
    ).scalars().all()
    return {
        "count": len(runs),
        "runs": [_run_payload(run, include_trades=False) for run in runs],
    }


@router.get("/backtests/{run_id}")
def get_backtest(run_id: int, db: Session = Depends(get_db)) -> dict:
    run = db.get(BacktestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Backtest not found")
    return _run_payload(run)


@router.get("/reports/performance")
def performance_report(db: Session = Depends(get_db)) -> dict:
    total_signals = db.execute(select(func.count(SignalRecord.id))).scalar_one()
    approved_signals = db.execute(
        select(func.count(SignalRecord.id)).where(SignalRecord.approved.is_(True))
    ).scalar_one()
    total_backtests = db.execute(select(func.count(BacktestRun.id))).scalar_one()
    accounts = db.execute(select(PaperAccount)).scalars().all()
    latest_run = db.execute(
        select(BacktestRun).order_by(BacktestRun.created_at.desc()).limit(1)
    ).scalar_one_or_none()

    return {
        "signals": {
            "total": int(total_signals or 0),
            "approved": int(approved_signals or 0),
        },
        "backtests": {
            "total": int(total_backtests or 0),
            "latest": _run_payload(latest_run, include_trades=False) if latest_run else None,
        },
        "paper_accounts": [
            {
                "id": account.id,
                "currency": account.currency,
                "starting_balance": account.starting_balance,
                "balance": account.balance,
                "label": account.label,
            }
            for account in accounts
        ],
        "label": "PAPER",
        "note": "Simulated figures only. No broker account is connected.",
    }


@router.get("/reports/signals.csv")
def signals_csv(
    limit: int = Query(default=500, ge=1, le=5000),
    db: Session = Depends(get_db),
) -> Response:
    records = db.execute(
        select(SignalRecord).order_by(SignalRecord.created_at.desc()).limit(limit)
    ).scalars().all()

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "id",
            "created_at",
            "symbol",
            "timeframe",
            "strategy",
            "direction",
            "bar_time",
            "entry_price",
            "stop_price",
            "target_price",
            "reward_risk",
            "approved",
            "gate_codes",
            "risk_lots",
            "risk_amount",
            "mode",
            "execution",
            "data_source",
        ]
    )
    for record in records:
        writer.writerow(
            [
                record.id,
                iso(record.created_at),
                record.symbol,
                record.timeframe,
                record.strategy,
                record.direction,
                iso(record.bar_time),
                record.entry_price,
                record.stop_price,
                record.target_price,
                record.reward_risk,
                record.approved,
                "|".join(record.gate_codes or []),
                record.risk_lots,
                record.risk_amount,
                record.mode,
                record.execution,
                record.data_source,
            ]
        )
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="mtaagrid-signals.csv"'},
    )
