"""Paper-trading simulation.

Every position and trade created here is simulated and labelled ``PAPER``.
There is no broker call: fills are modelled at the latest stored close plus
half of the configured spread, and stops/targets are evaluated against stored
candles.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.backtest.engine import _exit_for_bar
from app.config import Settings, settings
from app.db.models import PaperAccount, PaperPosition, PaperTrade, PaperTransaction, SignalRecord
from app.market_data.base import MarketDataProvider
from app.market_data.instruments import get_instrument, normalise_symbol, normalise_timeframe
from app.market_data.service import MarketDataService
from app.paper.transactions import accounting_totals, money, new_transaction
from app.risk.gate import RiskContext, evaluate_signal
from app.risk.sizing import quote_to_account_rate
from app.observability import metrics
from app.observability.notifications import notify
from app.services.analysis import persist_signal
from app.strategies.factory import build_strategy

logger = logging.getLogger(__name__)

PAPER = "PAPER"
SIMULATION_NOTE = "Simulated fill. No broker order was created and no real money moved."


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class PaperTradingService:
    def __init__(
        self,
        session: Session,
        config: Settings | None = None,
        provider: MarketDataProvider | None = None,
    ) -> None:
        self.session = session
        self.config = config or settings
        self.market = MarketDataService(session, self.config, provider)
        self.strategy = build_strategy()

    # --- account -------------------------------------------------------
    def get_account(self) -> PaperAccount:
        """Return the deployment sandbox ledger — and only the sandbox.

        A per-account paper ledger is now a row with ``trading_account_id`` set;
        this selection is restricted to ``NULL`` so the sandbox can never start
        spending a registered account's simulated money.
        """

        accounts = list(
            self.session.execute(
                select(PaperAccount)
                .where(PaperAccount.trading_account_id.is_(None))
                .order_by(PaperAccount.id)
            ).scalars().all()
        )
        if accounts:
            canonical = accounts[0]
            if len(accounts) > 1:
                #: A duplicate sandbox ledger is always a bootstrap accident: the
                #: row has no owner and no identity, so two are indistinguishable.
                #: Empty duplicates are removed; a duplicate that holds history is
                #: kept and reported rather than deleted.
                removed: list[int] = []
                for extra in accounts[1:]:
                    positions = self.session.execute(
                        select(func.count(PaperPosition.id)).where(
                            PaperPosition.account_id == extra.id
                        )
                    ).scalar_one()
                    trades = self.session.execute(
                        select(func.count(PaperTrade.id)).where(
                            PaperTrade.account_id == extra.id
                        )
                    ).scalar_one()
                    #: A ledger row now carries immutable financial entries. An
                    #: "empty" duplicate is only empty if it has none of those
                    #: either: deleting one would either fail the FK or destroy
                    #: evidence of money that moved.
                    entries = self.session.execute(
                        select(func.count(PaperTransaction.id)).where(
                            PaperTransaction.account_id == extra.id
                        )
                    ).scalar_one()
                    if not positions and not trades and not entries:
                        self.session.delete(extra)
                        removed.append(extra.id)
                if removed:
                    self.session.commit()
                    logger.info(
                        "Removed empty duplicate sandbox paper account(s) %s",
                        removed,
                        extra={"event": "paper_account_duplicates_removed"},
                    )
                remaining = [account for account in accounts if account.id not in removed]
                if len(remaining) > 1:
                    logger.warning(
                        "Multiple sandbox paper accounts hold history; using id=%s "
                        "of %s. Backtest ledgers are separate and unaffected.",
                        canonical.id,
                        [account.id for account in remaining],
                        extra={"event": "paper_account_duplicates"},
                    )
            return canonical

        starting = self.config.paper_starting_balance
        account = PaperAccount(
            currency=self.config.account_currency,
            starting_balance=starting,
            balance=starting,
            label=PAPER,
        )
        self.session.add(account)
        self.session.flush()
        if money(starting) > 0:
            self.session.add(
                new_transaction(
                    account_id=account.id,
                    transaction_type="INITIAL_CAPITAL",
                    amount=money(starting),
                    currency=account.currency,
                    previous_balance=0.0,
                    resulting_balance=money(starting),
                    initiated_by="ledger",
                    description=(
                        "initial virtual capital for the deployment paper sandbox"
                    ),
                )
            )
        self.session.commit()
        return account

    def open_positions(self, account: PaperAccount | None = None) -> list[PaperPosition]:
        account = account or self.get_account()
        return list(
            self.session.execute(
                select(PaperPosition).where(
                    PaperPosition.account_id == account.id,
                    PaperPosition.status == "OPEN",
                )
            ).scalars().all()
        )

    def _latest_close(self, symbol: str, timeframe: str) -> float | None:
        from app.market_data.storage import load_candles

        frame = load_candles(self.session, symbol, timeframe, limit=1)
        if frame.empty:
            return None
        return float(frame["close"].iloc[-1])

    def equity(self, account: PaperAccount | None = None) -> float:
        account = account or self.get_account()
        equity = float(account.balance)
        for position in self.open_positions(account):
            mark = self._latest_close(position.symbol, position.timeframe)
            if mark is None:
                continue
            sign = 1.0 if position.direction == "BUY" else -1.0
            conversion = quote_to_account_rate(position.symbol, self.config)
            equity += (
                (mark - position.entry_price)
                * sign
                * position.lots
                * get_instrument(position.symbol).contract_size
                * conversion
            )
        return round(equity, 2)

    def _day_context(
        self,
        account: PaperAccount,
        spread_pips: float,
        *,
        symbol: str | None = None,
        bar_age_minutes: float | None = None,
        data_gap_count: int | None = None,
    ) -> RiskContext:
        start_of_day = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        day_pnl = self.session.execute(
            select(func.coalesce(func.sum(PaperTrade.pnl), 0.0)).where(
                PaperTrade.account_id == account.id,
                PaperTrade.closed_at >= start_of_day,
            )
        ).scalar_one()
        trades_today = self.session.execute(
            select(func.count(PaperTrade.id)).where(
                PaperTrade.account_id == account.id,
                PaperTrade.closed_at >= start_of_day,
            )
        ).scalar_one()
        positions = self.open_positions(account)
        week_pnl, month_pnl, peak_equity, streak = self._risk_history(account)

        session_ok: bool | None = None
        session_reason = ""
        block_on_gaps = False
        try:
            from app.runtime_config.service import runtime

            session_ok, session_reason = runtime.session_ok()
            block_on_gaps = runtime.market_data().missing_candle_policy == "block"
        except Exception:  # pragma: no cover - settings store unavailable
            session_ok = None

        symbol_open = (
            sum(1 for position in positions if position.symbol == symbol)
            if symbol is not None
            else None
        )
        return RiskContext(
            equity=self.equity(account),
            starting_balance=float(account.starting_balance),
            open_positions=len(positions),
            open_risk_amount=sum(float(position.risk_amount) for position in positions),
            day_realized_pnl=float(day_pnl or 0.0),
            trades_today=int(trades_today or 0),
            symbol_has_open_position=False,
            spread_pips=spread_pips,
            week_realized_pnl=week_pnl,
            month_realized_pnl=month_pnl,
            peak_equity=peak_equity,
            consecutive_losses=streak,
            bar_age_minutes=bar_age_minutes,
            open_symbols=tuple(position.symbol for position in positions),
            symbol_open_count=symbol_open,
            session_ok=session_ok,
            session_reason=session_reason,
            data_gap_count=data_gap_count,
            block_on_data_gaps=block_on_gaps,
        )

    def _risk_history(
        self, account: PaperAccount
    ) -> tuple[float, float, float, int]:
        """Weekly and monthly realised P&L, equity high-water mark, loss streak.

        All of them are derived from the paper ledger itself, so a restart
        cannot reset them: the trades are the record.
        """

        start_of_week = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_of_week -= timedelta(days=start_of_week.weekday())
        start_of_month = start_of_week.replace(day=1)
        trades = list(
            self.session.execute(
                select(PaperTrade)
                .where(PaperTrade.account_id == account.id)
                .order_by(PaperTrade.closed_at.asc())
            ).scalars()
        )
        week_pnl = round(
            sum(
                float(trade.pnl)
                for trade in trades
                if _utc(trade.closed_at) >= start_of_week
            ),
            2,
        )
        month_pnl = round(
            sum(
                float(trade.pnl)
                for trade in trades
                if _utc(trade.closed_at) >= start_of_month
            ),
            2,
        )
        running = float(account.starting_balance)
        peak = running
        for trade in trades:
            running += float(trade.pnl)
            peak = max(peak, running)
        peak = max(peak, self.equity(account))
        streak = 0
        for trade in reversed(trades):
            if float(trade.pnl) < 0:
                streak += 1
            else:
                break
        return week_pnl, month_pnl, round(peak, 2), streak

    # --- lifecycle -----------------------------------------------------
    def _close_position(
        self,
        account: PaperAccount,
        position: PaperPosition,
        exit_price: float,
        exit_reason: str,
        closed_at: datetime,
    ) -> PaperTrade:
        sign = 1.0 if position.direction == "BUY" else -1.0
        conversion = quote_to_account_rate(position.symbol, self.config)
        fees = self.config.backtest_commission_per_lot * position.lots * 2.0
        gross = (
            (exit_price - position.entry_price)
            * sign
            * position.lots
            * get_instrument(position.symbol).contract_size
            * conversion
        )
        pnl = round(gross - fees, 2)
        planned_risk = float(position.risk_amount)
        trade = PaperTrade(
            account_id=account.id,
            position_id=position.id,
            symbol=position.symbol,
            timeframe=position.timeframe,
            direction=position.direction,
            lots=position.lots,
            entry_price=position.entry_price,
            exit_price=round(float(exit_price), 6),
            stop_price=position.stop_price,
            target_price=position.target_price,
            opened_at=position.opened_at,
            closed_at=closed_at,
            pnl=round(float(pnl), 2),
            r_multiple=round(pnl / planned_risk, 4) if planned_risk > 0 else 0.0,
            exit_reason=exit_reason,
            label=PAPER,
            note=SIMULATION_NOTE,
            commission=round(fees, 4),
            swap=0.0,
            slippage=0.0,
        )
        position.status = "CLOSED"
        previous = money(account.balance)
        resulting = money(previous + pnl)
        self.session.add(trade)
        self.session.flush()
        group = f"TRD-{trade.id}-{position.id}"
        running = previous
        for transaction_type, amount, description in (
            (
                "TRADE_PNL",
                money(pnl + fees),
                f"realised trading P&L on {position.symbol} {position.direction} "
                f"({exit_reason})",
            ),
            (
                "COMMISSION",
                money(-fees),
                f"simulated commission on {position.symbol} {position.direction}",
            ),
        ):
            if abs(amount) < 0.005:
                continue
            before = running
            running = money(running + amount)
            self.session.add(
                new_transaction(
                    account_id=account.id,
                    transaction_type=transaction_type,
                    amount=amount,
                    currency=account.currency,
                    previous_balance=before,
                    resulting_balance=running,
                    initiated_by="paper-sandbox",
                    description=description,
                    group_id=group,
                    related_position_id=position.id,
                    related_trade_id=trade.id,
                    detail={"virtual": True, "symbol": position.symbol},
                    reference_prefix="PTR",
                )
            )
        residual = money(resulting - running)
        if abs(residual) >= 0.005:
            self.session.add(
                new_transaction(
                    account_id=account.id,
                    transaction_type="ADJUSTMENT",
                    amount=residual,
                    currency=account.currency,
                    previous_balance=running,
                    resulting_balance=resulting,
                    initiated_by="paper-sandbox",
                    description=f"rounding reconciliation for trade {trade.id}",
                    group_id=group,
                    related_position_id=position.id,
                    related_trade_id=trade.id,
                    detail={"virtual": True, "rounding": True},
                    reference_prefix="PTR",
                )
            )
        account.balance = resulting
        account.updated_at = datetime.now(timezone.utc)
        account.last_activity_at = datetime.now(timezone.utc)
        return trade

    def _manage_positions(
        self,
        account: PaperAccount,
        frame: pd.DataFrame,
        symbol: str,
        timeframe: str,
    ) -> list[PaperTrade]:
        instrument = get_instrument(symbol)
        half_spread = self.config.backtest_spread_pips * instrument.pip_size / 2.0
        closed: list[PaperTrade] = []

        positions = [
            position
            for position in self.open_positions(account)
            if position.symbol == symbol and position.timeframe == timeframe
        ]
        for position in positions:
            # Only bars strictly after the signal bar can trigger an exit.
            later = frame[frame["timestamp"] > pd.Timestamp(_utc(position.bar_time))]
            for bar in later.itertuples(index=False):
                exit_price, reason = _exit_for_bar(
                    position.direction,
                    position.stop_price,
                    position.target_price,
                    pd.Series(
                        {
                            "open": bar.open,
                            "high": bar.high,
                            "low": bar.low,
                            "close": bar.close,
                        }
                    ),
                    half_spread,
                )
                if exit_price is not None and reason is not None:
                    trade = self._close_position(
                        account, position, exit_price, reason, _utc(bar.timestamp)
                    )
                    closed.append(trade)
                    break
        if closed:
            self.session.commit()
            metrics.increment("paper_trades_closed", len(closed))
            for trade in closed:
                notify(
                    "paper_trade_closed",
                    "A simulated paper position was closed.",
                    symbol=trade.symbol,
                    timeframe=trade.timeframe,
                    mode="paper",
                )
        return closed

    def tick(self, symbol: str, timeframe: str, limit: int | None = None) -> dict:
        symbol = normalise_symbol(symbol)
        timeframe = normalise_timeframe(timeframe)
        if limit is None:
            try:
                from app.runtime_config.service import runtime

                limit = runtime.market_data().history_bars
            except Exception:  # pragma: no cover - settings store unavailable
                limit = 400
        bundle = self.market.get_candles(symbol, timeframe, limit=limit)
        frame = bundle.frame
        account = self.get_account()

        closed = self._manage_positions(account, frame, symbol, timeframe)
        signal = None
        decision = None
        opened = None
        record = None

        if len(frame) > self.strategy.required_history + 1:
            prepared = self.strategy.prepare(frame)
            signal = self.strategy.evaluate(prepared)

        if signal is not None:
            spread_pips = self.config.backtest_spread_pips
            # Freshness is enforced for real feeds.  A synthetic provider is a
            # labelled simulation, not market data: its bar age is meaningless,
            # and the response says so instead of pretending the feed is live.
            bar_age_minutes = (
                None
                if bundle.is_synthetic
                else float(bundle.quality.get("last_bar_age_minutes") or 0.0)
            )
            context = self._day_context(
                account,
                spread_pips,
                symbol=symbol,
                bar_age_minutes=bar_age_minutes,
                data_gap_count=int(bundle.quality.get("missing_bars") or 0),
            )
            context = RiskContext(
                equity=context.equity,
                starting_balance=context.starting_balance,
                open_positions=context.open_positions,
                open_risk_amount=context.open_risk_amount,
                day_realized_pnl=context.day_realized_pnl,
                trades_today=context.trades_today,
                symbol_has_open_position=any(
                    position.symbol == symbol and position.timeframe == timeframe
                    for position in self.open_positions(account)
                ),
                spread_pips=spread_pips,
                week_realized_pnl=context.week_realized_pnl,
                month_realized_pnl=context.month_realized_pnl,
                peak_equity=context.peak_equity,
                consecutive_losses=context.consecutive_losses,
                bar_age_minutes=context.bar_age_minutes,
                open_symbols=context.open_symbols,
                symbol_open_count=context.symbol_open_count,
                session_ok=context.session_ok,
                session_reason=context.session_reason,
                data_gap_count=context.data_gap_count,
                block_on_data_gaps=context.block_on_data_gaps,
            )
            # The fill is modelled at the latest close +/- half spread, so the
            # gate sizes the position against that price: the stop distance (and
            # therefore the planned loss) is measured from the fill.
            instrument = get_instrument(symbol)
            half_spread = self.config.backtest_spread_pips * instrument.pip_size / 2.0
            sign = 1.0 if signal.direction == "BUY" else -1.0
            entry = float(frame["close"].iloc[-1]) + sign * half_spread
            fill_signal = replace(signal, entry_price=entry)
            decision = evaluate_signal(fill_signal, context, self.config)
            if not decision.approved:
                metrics.increment("risk_rejections")
                notify(
                    "risk_rejected",
                    "The paper risk gate refused a signal.",
                    symbol=symbol,
                    timeframe=timeframe,
                    code=decision.display_code,
                )
            record = persist_signal(
                self.session,
                signal,
                decision,
                self.config.analysis_mode_label,
                bundle.source,
            )
            self.session.commit()

            already_open = any(
                position.symbol == symbol and position.timeframe == timeframe
                for position in self.open_positions(account)
            )
            if decision.approved and decision.sizing and not already_open:
                opened = PaperPosition(
                    account_id=account.id,
                    signal_id=record.id if record else None,
                    strategy=signal.strategy,
                    symbol=symbol,
                    timeframe=timeframe,
                    direction=signal.direction,
                    lots=decision.sizing.lots,
                    entry_price=round(entry, 6),
                    stop_price=float(signal.stop_price),
                    target_price=float(signal.target_price),
                    # Open risk is the worst case this position can lose,
                    # including spread and commission, not the unused budget.
                    risk_amount=float(decision.sizing.planned_loss),
                    bar_time=signal.bar_time,
                    opened_at=datetime.now(timezone.utc),
                    status="OPEN",
                    label=PAPER,
                )
                self.session.add(opened)
                self.session.commit()
                metrics.increment("paper_positions_opened")
                notify(
                    "paper_trade_opened",
                    "A simulated paper position was opened.",
                    symbol=symbol,
                    timeframe=timeframe,
                    mode="paper",
                )

        return {
            "account": self.account_summary(account),
            "closed": [self._trade_payload(trade) for trade in closed],
            "signal": signal.to_dict() if signal else None,
            "risk": decision.to_dict() if decision else None,
            "opened": self._position_payload(opened) if opened else None,
            "data": bundle.meta(),
            "label": PAPER,
            "execution": "NONE (paper simulation only)",
        }

    # --- reporting -----------------------------------------------------
    def _trade_payload(self, trade: PaperTrade) -> dict:
        return {
            "id": trade.id,
            "symbol": trade.symbol,
            "timeframe": trade.timeframe,
            "direction": trade.direction,
            "lots": trade.lots,
            "entry_price": trade.entry_price,
            "exit_price": trade.exit_price,
            "opened_at": _utc(trade.opened_at).isoformat(),
            "closed_at": _utc(trade.closed_at).isoformat(),
            "pnl": trade.pnl,
            "r_multiple": trade.r_multiple,
            "exit_reason": trade.exit_reason,
            "label": trade.label,
            "note": trade.note,
        }

    def _position_payload(self, position: PaperPosition) -> dict:
        mark = self._latest_close(position.symbol, position.timeframe)
        sign = 1.0 if position.direction == "BUY" else -1.0
        conversion = quote_to_account_rate(position.symbol, self.config)
        unrealised = 0.0
        if mark is not None:
            unrealised = (
                (mark - position.entry_price)
                * sign
                * position.lots
                * get_instrument(position.symbol).contract_size
                * conversion
            )
        return {
            "id": position.id,
            "signal_id": position.signal_id,
            "strategy": position.strategy,
            "symbol": position.symbol,
            "timeframe": position.timeframe,
            "direction": position.direction,
            "lots": position.lots,
            "entry_price": position.entry_price,
            "stop_price": position.stop_price,
            "target_price": position.target_price,
            "risk_amount": position.risk_amount,
            "bar_time": _utc(position.bar_time).isoformat(),
            "opened_at": _utc(position.opened_at).isoformat(),
            "mark_price": mark,
            "unrealised_pnl": round(unrealised, 2),
            "status": position.status,
            "label": position.label,
        }

    def account_summary(self, account: PaperAccount | None = None) -> dict:
        account = account or self.get_account()
        positions = self.open_positions(account)
        equity = self.equity(account)
        floating = round(equity - float(account.balance), 2)
        leverage = float(self.config.paper_default_leverage)
        used_margin = 0.0
        for position in positions:
            conversion = quote_to_account_rate(position.symbol, self.config)
            used_margin += (
                float(position.lots)
                * float(get_instrument(position.symbol).contract_size)
                * float(position.entry_price)
                * float(conversion)
                / max(leverage, 1e-9)
            )
        used_margin = round(used_margin, 2)
        realised = self.session.execute(
            select(func.coalesce(func.sum(PaperTrade.pnl), 0.0)).where(
                PaperTrade.account_id == account.id
            )
        ).scalar_one()
        totals = accounting_totals(self.session, account.id)
        ledger_total = totals["ledger_total"]
        return {
            "id": account.id,
            "currency": account.currency,
            "starting_balance": account.starting_balance,
            "balance": account.balance,
            "equity": equity,
            "floating_pnl": floating,
            #: Trading P&L only; capital movements are separate totals.
            "realised_pnl": round(float(realised or 0.0), 2),
            "used_margin": used_margin,
            "free_margin": round(equity - used_margin, 2),
            "margin_level": (
                None if used_margin <= 0 else round(equity / used_margin * 100.0, 2)
            ),
            "leverage": leverage,
            "pending_orders": 0,
            "open_positions": len(positions),
            "open_risk": round(sum(float(position.risk_amount) for position in positions), 2),
            "risk_budget_per_trade": round(
                self.equity(account) * self.config.risk_per_trade_pct / 100.0, 2
            ),
            "deposits_total": totals["deposits_total"],
            "withdrawals_total": totals["withdrawals_total"],
            "adjustments_total": totals["adjustments_total"],
            "trading_pnl": totals["trading_pnl"],
            "commissions_total": totals["commissions_total"],
            "swaps_total": totals["swaps_total"],
            "ledger_total": ledger_total,
            "ledger_reconciled": abs(ledger_total - float(account.balance)) < 0.01,
            "label": account.label,
            "simulated": True,
            "is_broker_balance": False,
            "status": "SIMULATED",
            # Backtests keep their own ledger and starting balance; nothing a
            # backtest does can move this balance.
            "ledger": "paper_accounts/paper_positions/paper_trades",
            "ledger_tables": (
                "paper_accounts/paper_positions/paper_trades/paper_transactions"
            ),
            "backtests_affect_this_balance": False,
            "note": SIMULATION_NOTE,
        }

    def positions(self) -> list[dict]:
        account = self.get_account()
        return [self._position_payload(position) for position in self.open_positions(account)]

    def trades(self, limit: int = 100) -> list[dict]:
        account = self.get_account()
        rows = self.session.execute(
            select(PaperTrade)
            .where(PaperTrade.account_id == account.id)
            .order_by(PaperTrade.closed_at.desc())
            .limit(limit)
        ).scalars().all()
        return [self._trade_payload(trade) for trade in rows]

    def performance(self) -> dict:
        from app.backtest.metrics import compute_metrics

        account = self.get_account()
        trades = self.session.execute(
            select(PaperTrade)
            .where(PaperTrade.account_id == account.id)
            .order_by(PaperTrade.closed_at.asc())
        ).scalars().all()

        class _TradeLike:
            def __init__(self, pnl: float, r: float) -> None:
                self.pnl = pnl
                self.r_multiple = r

        simplified = [_TradeLike(float(trade.pnl), float(trade.r_multiple)) for trade in trades]
        # An equity curve is built from the paper ledger only: the starting
        # balance plus each closed trade's realised P&L.  It never reads a
        # broker account.  With no trades the curve is a single current point.
        equity_curve: list[dict] = []
        running_equity = float(account.starting_balance)
        for trade in trades:
            running_equity += float(trade.pnl)
            equity_curve.append(
                {
                    "timestamp": _utc(trade.closed_at).isoformat(),
                    "equity": round(running_equity, 2),
                }
            )
        if not equity_curve:
            equity_curve = [
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "equity": round(float(account.balance), 2),
                }
            ]
        metrics = compute_metrics(
            trades=simplified,
            equity_curve=equity_curve,
            starting_balance=float(account.starting_balance),
            timeframe="H1",
            bars=max(1, len(trades)),
            exposure_bars=0,
        )
        return {
            "account": self.account_summary(account),
            "metrics": metrics,
            "labels": PAPER,
            "note": SIMULATION_NOTE,
        }

    def reset(self) -> dict:
        account = self.get_account()
        previous = money(account.balance)
        target = money(account.starting_balance)
        difference = money(target - previous)
        if abs(difference) >= 0.005:
            self.session.add(
                new_transaction(
                    account_id=account.id,
                    transaction_type="ADJUSTMENT",
                    amount=difference,
                    currency=account.currency,
                    previous_balance=previous,
                    resulting_balance=target,
                    initiated_by="operator",
                    description=(
                        "operator reset of the deployment paper sandbox; completed "
                        "financial ledger entries are retained"
                    ),
                    detail={"virtual": True, "reset": True},
                )
            )
        self.session.execute(
            delete(PaperTrade).where(PaperTrade.account_id == account.id)
        )
        self.session.execute(
            delete(PaperPosition).where(PaperPosition.account_id == account.id)
        )
        account.balance = target
        account.updated_at = datetime.now(timezone.utc)
        account.last_activity_at = datetime.now(timezone.utc)
        self.session.commit()
        logger.info("Paper account reset", extra={"event": "paper_reset"})
        return self.account_summary(account)
