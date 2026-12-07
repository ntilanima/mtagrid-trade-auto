"""Signal analysis: data -> indicators -> strategy -> risk -> record."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, settings
from app.db.models import PaperAccount, PaperPosition, PaperTrade, SignalRecord
from app.market_data.base import MarketDataProvider
from app.market_data.service import MarketDataError, MarketDataService
from app.risk.gate import RiskContext, evaluate_signal
from app.strategies import EmaTrendStrategy, get_strategy
from app.strategies.base import TradeSignal
from app.strategies.scoring import SignalScorer

logger = logging.getLogger(__name__)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _strategy_version(name: str) -> str:
    """The registered version of the strategy that produced ``signal``.

    An unregistered name records an empty version rather than failing the insert:
    a signal that already happened must still be storable, and an empty version is
    honest about the fact that nothing declared one.
    """

    try:
        from app.strategies.registry import registry

        return registry.get(name).version
    except Exception:  # noqa: BLE001 - recording must not depend on the registry
        return ""


def persist_signal(
    session: Session,
    signal: TradeSignal,
    decision,
    mode: str,
    data_source: str,
) -> SignalRecord:
    """Record a signal once per strategy/instrument/bar."""

    existing = session.execute(
        select(SignalRecord).where(
            SignalRecord.strategy == signal.strategy,
            SignalRecord.symbol == signal.symbol,
            SignalRecord.timeframe == signal.timeframe,
            SignalRecord.bar_time == signal.bar_time,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    record = SignalRecord(
        strategy=signal.strategy,
        strategy_version=_strategy_version(signal.strategy),
        symbol=signal.symbol,
        timeframe=signal.timeframe,
        direction=signal.direction,
        bar_time=signal.bar_time,
        entry_price=float(signal.entry_price),
        stop_price=float(signal.stop_price),
        target_price=float(signal.target_price),
        reward_risk=float(signal.reward_risk),
        atr=float(signal.atr),
        rsi=float(signal.rsi),
        adx=float(signal.adx),
        reasons=list(signal.reasons),
        approved=bool(decision.approved),
        gate_codes=list(decision.codes),
        risk_lots=float(decision.lots),
        # The risk actually planned for this setup (stop distance + costs), so
        # the stored audit value can never exceed the configured budget.
        risk_amount=float(decision.planned_loss),
        mode=mode,
        execution="NONE",
        data_source=data_source,
    )
    session.add(record)
    session.flush()
    return record


def indicator_snapshot(prepared) -> dict:
    row = prepared.iloc[-1]
    keys = {
        "ema20": "ema20",
        "ema50": "ema50",
        "ema100": "ema100",
        "ema200": "ema200",
        "rsi14": "rsi14",
        "macd": "macd",
        "macd_signal": "macd_signal",
        "macd_hist": "macd_hist",
        "atr14": "atr14",
        "adx14": "adx14",
        "plus_di": "plus_di",
        "minus_di": "minus_di",
        "bb_upper": "bb_upper",
        "bb_middle": "bb_middle",
        "bb_lower": "bb_lower",
        "bb_width": "bb_width",
        "stoch_rsi_k": "stoch_rsi_k",
        "stoch_rsi_d": "stoch_rsi_d",
        "avg_volume20": "avg_volume20",
        "support": "support",
        "resistance": "resistance",
    }
    payload: dict[str, float | None] = {}
    for key, column in keys.items():
        value = row.get(column)
        payload[key] = None if value is None or value != value else round(float(value), 6)
    payload["close"] = round(float(row["close"]), 6)
    payload["bar_time"] = row["timestamp"].isoformat()
    return payload


class AnalysisService:
    """Runs the deterministic pipeline for research scans."""

    def __init__(
        self,
        session: Session,
        config: Settings | None = None,
        provider: MarketDataProvider | None = None,
        strategy_name: str | None = None,
        account_id: str | None = None,
    ) -> None:
        self.session = session
        self.config = config or settings
        self.market = MarketDataService(session, self.config, provider)
        self.strategy = get_strategy(strategy_name)
        #: When set, bars come from that account's own broker session instead of the
        #: shared stored series. The pipeline below is identical either way.
        self.account_id = account_id

    def bundle(self, symbol: str, timeframe: str, limit: int = 400):
        """Candles for this call: the shared series, or one account's own feed."""

        from app.market_data.account_feed import bundle_for

        return bundle_for(
            self.session,
            self.config,
            symbol,
            timeframe,
            limit,
            account_id=self.account_id,
        )

    def risk_context(self, symbol: str, timeframe: str, spread_pips: float) -> RiskContext:
        account = self.session.execute(
            select(PaperAccount).order_by(PaperAccount.id)
        ).scalars().first()
        starting_balance = (
            float(account.starting_balance) if account else self.config.paper_starting_balance
        )
        balance = float(account.balance) if account else starting_balance

        positions = self.session.execute(
            select(PaperPosition).where(PaperPosition.status == "OPEN")
        ).scalars().all()
        open_positions = len(positions)
        open_risk = sum(float(position.risk_amount) for position in positions)
        symbol_open = any(
            position.symbol == symbol and position.timeframe == timeframe
            for position in positions
        )

        start_of_day = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        day_pnl = self.session.execute(
            select(func.coalesce(func.sum(PaperTrade.pnl), 0.0)).where(
                PaperTrade.closed_at >= start_of_day
            )
        ).scalar_one()
        trades_today = self.session.execute(
            select(func.count(PaperTrade.id)).where(
                PaperTrade.closed_at >= start_of_day
            )
        ).scalar_one()

        return RiskContext(
            equity=balance,
            starting_balance=starting_balance,
            open_positions=open_positions,
            open_risk_amount=float(open_risk),
            day_realized_pnl=float(day_pnl or 0.0),
            trades_today=int(trades_today or 0),
            symbol_has_open_position=symbol_open,
            spread_pips=spread_pips,
        )

    def scan(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 400,
        persist: bool = True,
    ) -> dict:
        bundle = self.bundle(symbol, timeframe, limit)
        frame = bundle.frame
        prepared = self.strategy.prepare(frame)

        signal = None
        if len(prepared) > self.strategy.required_history:
            signal = self.strategy.evaluate(prepared)

        spread_pips = self.config.backtest_spread_pips
        context = self.risk_context(bundle.symbol, bundle.timeframe, spread_pips)
        decision = evaluate_signal(signal, context, self.config)

        # Confidence is advisory: it never approves, sizes or opens a trade,
        # and the strategy above stays the only source of setups.
        scorer = SignalScorer()
        setup = scorer.score(prepared)
        signal_score = scorer.attach(signal, prepared) if signal is not None else None

        record_id = None
        if signal is not None and persist:
            record = persist_signal(
                self.session,
                signal,
                decision,
                self.config.analysis_mode_label,
                bundle.source,
            )
            record_id = record.id
            self.session.commit()

        return {
            "symbol": bundle.symbol,
            "timeframe": bundle.timeframe,
            "strategy": self.strategy.name,
            "mode": self.config.trading_mode,
            "data": bundle.meta(),
            "last_bar": prepared.iloc[-1]["timestamp"].isoformat(),
            "indicators": indicator_snapshot(prepared),
            "signal": signal.to_dict() if signal else None,
            "setup": setup.to_dict(),
            "signal_score": (signal_score.to_dict() if signal_score else None),
            "risk": decision.to_dict(),
            "signal_record_id": record_id,
            "execution": "NONE (research/paper only)",
            "label": "PAPER",
        }

    def scan_many(
        self,
        timeframe: str,
        symbols: list[str] | None = None,
        limit: int = 400,
    ) -> list[dict]:
        """Scan each symbol, isolating a failure to the instrument that failed.

        An instrument with no feed must not take the board down with it: a broker
        that does not carry XAUUSD used to make ``/api/analysis/scan`` answer 503,
        so one unavailable symbol hid the seven that were fine. The failing row
        says which symbol failed and why, and carries no signal, no risk verdict
        and no price — nothing is filled in to keep the table rectangular.
        """

        results = []
        for symbol in symbols or self.config.symbol_list:
            try:
                results.append(self.scan(symbol, timeframe, limit=limit))
            except (MarketDataError, ValueError) as exc:
                logger.warning(
                    "Scan failed for %s %s: %s", symbol, timeframe, exc
                )
                results.append(
                    {
                        "symbol": str(symbol).strip().upper(),
                        "timeframe": str(timeframe).strip().upper(),
                        "strategy": self.strategy.name,
                        "mode": self.config.trading_mode,
                        "data": None,
                        "last_bar": None,
                        "indicators": None,
                        "signal": None,
                        "setup": None,
                        "signal_score": None,
                        "risk": None,
                        "signal_record_id": None,
                        "execution": "NONE (research/paper only)",
                        "label": "PAPER",
                        "error": {
                            "code": type(exc).__name__,
                            "message": str(exc),
                        },
                    }
                )
        return results

