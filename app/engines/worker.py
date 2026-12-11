"""One account's trading loop body.

A worker is deliberately boring: it evaluates the newest closed bar for each
configured symbol/timeframe, and then either submits through the shared gate or
records that the signal was paper-only.  All the interesting safety lives in
:mod:`app.risk.gate`, :mod:`app.execution.account_engine` and the supervisor;
this class only decides *when* to ask.

``entries_blocked`` is set at startup when the broker holds a position without a
stop, or one the instrument table cannot price.  A blocked engine still ticks (so
heartbeats and market data stay live) but refuses new entries, and says why.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

import pandas as pd

from app.broker.base import BrokerAdapter
from app.broker.errors import BrokerError
from app.config import Settings, settings
from app.engines.context import build_context, summarise_positions
from app.engines.policies import PolicyAction, evaluate_policies
from app.engines.service import EngineService
from app.engines.wiring import BROKER_MODES
from app.execution.account_engine import AccountExecutionEngine
from app.market_data.base import CANDLE_COLUMNS
from app.risk.account_state import AccountDailyStateService, account_daily_state
from app.strategies.base import Strategy, TradeSignal

__all__ = ["EngineWorker", "frame_from_rows"]

logger = logging.getLogger(__name__)

FrameBuilder = Callable[[list[dict[str, Any]]], pd.DataFrame]


def frame_from_rows(
    rows: Any, symbol: str | None = None, timeframe: str | None = None
) -> pd.DataFrame:
    """Normalise broker candles into the frame the strategy expects.

    ``symbol`` and ``timeframe`` are attached as columns when provided, because
    strategies such as ``ema_trend_rsi_adx`` read them from the prepared frame
    (``FRAME_COLUMNS`` lists them as standard frame columns).
    """

    frame = pd.DataFrame(list(rows or []))
    if frame.empty:
        return pd.DataFrame(columns=CANDLE_COLUMNS + ["symbol", "timeframe"])
    for column in CANDLE_COLUMNS:
        if column not in frame.columns:
            frame[column] = 0.0 if column != "timestamp" else pd.Timestamp.utcnow()
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce").astype(float)
    frame = frame.dropna(subset=["open", "high", "low", "close"])
    if symbol is not None:
        frame["symbol"] = symbol
    if timeframe is not None:
        frame["timeframe"] = timeframe
    return frame.sort_values("timestamp").reset_index(drop=True)


@dataclass
class TickSummary:
    engine_id: str
    ticks: int = 0
    signals: int = 0
    outcomes: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    market_data: bool = False
    submitted: int = 0
    rejected: int = 0
    equity: float | None = None
    #: A protective policy that fired during this tick.  The supervisor pauses
    #: the engine and records it; the worker never decides its own fate silently.
    policy_stop: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "ticks": self.ticks,
            "signals": self.signals,
            "outcomes": self.outcomes,
            "notes": self.notes,
            "market_data": self.market_data,
            "submitted": self.submitted,
            "rejected": self.rejected,
            "equity": self.equity,
            "policy_stop": self.policy_stop,
        }


class EngineWorker:
    """Evaluate signals for exactly one account."""

    def __init__(
        self,
        *,
        engine: Mapping[str, Any],
        account: Mapping[str, Any],
        strategy: Strategy,
        market_data: Callable[[str, str, int], Any],
        service: EngineService,
        adapter: BrokerAdapter | None = None,
        execution: AccountExecutionEngine | None = None,
        snapshot: Callable[[], Mapping[str, Any]] | None = None,
        config: Settings | None = None,
        history_limit: int = 400,
        session_check: Callable[[], tuple[bool, str]] | None = None,
        state_service: AccountDailyStateService | None = None,
        interval_seconds: int = 60,
        cycle_supervisor: Any | None = None,
        agent_reviewer: Any | None = None,
        universe: Any | None = None,
        universe_source: Any | None = None,
    ) -> None:

        self.engine = dict(engine)
        self.account = dict(account)
        self.engine_id = str(engine.get("engine_id") or "")
        self.account_id = str(account.get("id") or "")
        self.strategy = strategy
        self.market_data = market_data
        self.service = service
        self.adapter = adapter
        self.execution = execution
        self.snapshot = snapshot
        self.config = config or settings
        self.history_limit = int(history_limit)
        self.session_check = session_check
        self.state_service = state_service or account_daily_state
        self.interval_seconds = max(10, int(interval_seconds or 60))
        #: M7: when present, every submission goes through a supervised cycle —
        #: data → proposal → risk → portfolio → authorisation → execution — and the
        #: order carries a signed token the executor verifies. ``None`` keeps the
        #: direct path, so this is a switch rather than a silent rewrite of every
        #: running engine.
        self.cycle_supervisor = cycle_supervisor
        #: M6: when present, the supervised cycle also runs SCOUT, ANALYST and
        #: SKEPTIC before the risk gate. ``None`` keeps the six-stage cycle.
        self.agent_reviewer = agent_reviewer
        #: Autonomous market-universe selection (AUTOMATIC mode). ``None`` keeps
        #: the fixed symbol list, so a manual account behaves exactly as before.
        self.universe = universe
        self.universe_source = universe_source
        self.last_universe_report: Any | None = None
        self._universe_selected: list[str] = []
        self._universe_at = None
        #: M5: one adjudicator for this instrument's data. The verdict is stored on the
        #: worker so the supervised cycle's data stage can report it, rather than the
        #: stage inventing a second opinion.
        from app.market_data.guard import DataGuard

        self.data_guard = DataGuard(self.config)
        self.last_data_verdict: Any | None = None


        self.daily_state: dict[str, Any] | None = None
        self.data_failures = 0
        self.last_facts: dict[str, Any] = {}

        self.symbols = [str(item).upper() for item in engine.get("symbols") or []]
        self.timeframes = [str(item).upper() for item in engine.get("timeframes") or []]
        self.mode = str(account.get("execution_mode") or "disabled")
        self.entries_blocked = False
        self.block_reason = ""
        self.peak_equity: float | None = engine.get("peak_equity")
        self.started = False

    @property
    def executes(self) -> bool:
        """True when this worker has an adapter *and* an execution engine.

        ``demo`` and ``live`` get a broker adapter; ``paper`` gets the account's
        own ledger adapter; both act on a signal. Only ``disabled`` — or a mode
        the factory refused — has neither, and that is the single case that
        records a signal instead of acting on it.
        """

        return self.execution is not None and self.adapter is not None

    @property
    def reaches_broker(self) -> bool:
        """True only for the modes whose adapter talks to a broker.

        A paper account fills in its own ledger; it must never be counted as a
        broker session by a readiness report, an authorisation check or a
        console card that is asking about a broker.
        """

        return self.mode in BROKER_MODES

    @property
    def submits_to_broker(self) -> bool:
        """Whether a signal becomes an order anywhere — broker *or* ledger.

        Kept under its historical name because the readiness reports and the
        factory read it; :attr:`reaches_broker` is the question to ask when the
        answer must be about a broker. ``paper`` returns ``True`` here now, which
        is the whole point of the ledger adapter: a paper account that records a
        signal and stops is not behaving like a demo account.
        """

        return self.executes

    # --- lifecycle -----------------------------------------------------
    def startup(self) -> dict[str, Any]:
        """Connect, reconcile the book, and decide whether entries are allowed."""

        if self.adapter is not None and not self.adapter.is_connected:
            self.adapter.connect()
        positions = []
        equity: float | None = None
        if self.adapter is not None:
            positions = self.adapter.positions()
            equity = self.adapter.account_info().equity
        elif self.snapshot is not None:
            # Paper mode: read the book without an execution adapter.
            payload = self.snapshot()
            equity = payload.get("equity")
        summary = summarise_positions(positions, self.config)
        reasons: list[str] = []
        if summary["unprotected"]:
            reasons.append(
                f"{len(summary['unprotected'])} position(s) without a stop"
            )
        if summary["unpriced"]:
            reasons.append(f"{len(summary['unpriced'])} position(s) that cannot be priced")
        self.entries_blocked = bool(reasons)
        self.block_reason = "; ".join(reasons)
        status = (
            f"reconciled: {summary['open_positions']} open position(s), "
            f"risk {summary['open_risk_amount']:.2f}; "
            + (self.block_reason if self.entries_blocked else "entries allowed")
        )
        self.service.record_reconcile(self.engine_id, status)
        if equity is not None:
            self.peak_equity = self.service.record_peak(self.engine_id, equity)
        balance = None
        if self.adapter is not None:
            balance = self.adapter.account_info().balance
        elif self.snapshot is not None:
            balance = self.snapshot().get("balance")
        if equity is not None or balance is not None:
            self.daily_state = self.state_service.observe(
                self.account_id, balance=balance, equity=equity
            )
        # No broker facts at all: the trading day stays unset rather than being
        # created with a zero opening balance, which would fake a loss limit of 0.

        self.started = True
        logger.info(
            "Engine worker started",
            extra={
                "event": "engine_worker_started",
                "engine": self.engine_id,
                "account": self.account_id,
                "mode": self.mode,
                "entries_blocked": self.entries_blocked,
            },
        )
        return {
            "engine_id": self.engine_id,
            "started": True,
            "mode": self.mode,
            "entries_blocked": self.entries_blocked,
            "block_reason": self.block_reason,
            "reconcile_status": status,
            "equity": equity,
            "positions": summary["open_positions"],
        }

    def shutdown(self) -> None:
        # Idempotent: the supervisor may close a worker from its loop's finally and
        # again from the operator's stop path.
        if not self.started:
            return
        if self.adapter is not None:
            try:
                self.adapter.disconnect()
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug(
                    "Engine adapter disconnect failed",
                    extra={"event": "engine_disconnect_failed", "engine": self.engine_id},
                )
        self.started = False

    # --- the loop body -------------------------------------------------
    def tick(self) -> dict[str, Any]:
        """One evaluation pass.  Raises only for a programming error."""

        summary = TickSummary(engine_id=self.engine_id)
        if not self.started:
            self.startup()
        # Position management is not the scheduler's job: an engine process must
        # protect, trail and time out its own book even when no global cycle runs.
        self._maintain(summary)

        if not self.timeframes:
            summary.notes.append("NO_TIMEFRAMES: the engine has no timeframe")
            self.service.heartbeat(self.engine_id, tick=True)
            return summary.to_dict()

        active_symbols = self._active_symbols()
        if not active_symbols:
            automatic = self.universe is not None and getattr(
                getattr(self.universe, "config", None), "automatic", False
            )
            summary.notes.append(
                "UNIVERSE_EMPTY: no eligible instrument to evaluate"
                if automatic
                else "NO_INSTRUMENTS: the engine has no symbol/timeframe"
            )
            self.service.heartbeat(self.engine_id, tick=True)
            return summary.to_dict()

        for symbol in active_symbols:
            for timeframe in self.timeframes:
                self._evaluate(symbol, timeframe, summary)

        self.service.heartbeat(
            self.engine_id,
            tick=True,
            market_data=summary.market_data,
            executed=summary.submitted > 0,
        )
        self.service.bump_orders(
            self.engine_id, submitted=summary.submitted, rejected=summary.rejected
        )
        action = self._policy_check()
        if action is not None:
            summary.policy_stop = action.to_dict()
            self.state_service.set_policy(
                self.account_id, action.code, action.message
            )
        return summary.to_dict()

    def _active_symbols(self) -> list[str]:
        """The instruments to evaluate this tick.

        MANUAL mode (or no scanner) returns the engine's configured symbols
        unchanged.  AUTOMATIC mode asks the universe scanner to discover, score
        and rank the broker's instruments, then selects the best within the
        monitored cap — re-scanned at most every ``reassess_seconds`` so a full
        discovery does not run on every tick.  A scan failure falls back to the
        configured symbols rather than wedging the engine.
        """

        scanner = self.universe
        source = self.universe_source
        if scanner is None or source is None or not getattr(
            getattr(scanner, "config", None), "automatic", False
        ):
            return list(self.symbols)

        now = datetime.now(timezone.utc)
        ttl = float(getattr(scanner.config, "reassess_seconds", 300) or 300)
        if (
            self._universe_at is not None
            and (now - self._universe_at).total_seconds() < ttl
        ):
            return list(self._universe_selected)

        try:
            report = scanner.scan(source, now=now)
            selected = scanner.select(
                report, max_monitored=scanner.config.max_monitored
            )
        except Exception as exc:  # noqa: BLE001 - a scan failure must not stop the engine
            self.service.heartbeat(
                self.engine_id,
                tick=False,
                error=f"universe scan failed: {type(exc).__name__}",
            )
            logger.warning(
                "Market-universe scan failed; using configured symbols",
                extra={
                    "event": "universe_scan_failed",
                    "engine": self.engine_id,
                    "reason": type(exc).__name__,
                },
            )
            return list(self.symbols)

        self.last_universe_report = report
        self._universe_selected = list(selected)
        self._universe_at = now
        logger.info(
            "Market universe scanned",
            extra={
                "event": "universe_scanned",
                "engine": self.engine_id,
                "monitored": len(selected),
                "eligible": sum(1 for c in report.candidates if c.eligible),
            },
        )
        return list(selected)

    def _persist_signal(self, signal: TradeSignal) -> None:
        """Record the signal independently of whether it becomes an order.

        The ledger answers "what was sent"; this answers "what was seen".  A
        failed write is logged and contained: signal history is evidence, not a
        precondition for protecting the account.
        """

        try:
            from app.db.database import SessionLocal
            from app.execution.signals import persist_signal

            with SessionLocal() as session:
                persist_signal(
                    session,
                    signal=signal,
                    config=self.config,
                    source=str(
                        getattr(self.config, "market_data_provider", "unknown")
                    ),
                    execution="ENGINE",
                )
                session.commit()
        except Exception as exc:  # noqa: BLE001 - history must not stop trading
            logger.warning(
                "Signal could not be persisted",
                extra={
                    "event": "signal_persist_failed",
                    "engine": self.engine_id,
                    "reason": type(exc).__name__,
                },
            )

    def _maintain(self, summary: TickSummary) -> None:
        """Manage and reconcile this account's open positions.

        Runs before every evaluation pass and is contained: a broker timeout in
        maintenance must not stop the engine from ticking, and it must not block the
        protective policies.  The result is recorded on the engine row so a console
        reads maintenance from the record rather than from the log.
        """

        if self.execution is None or self.adapter is None:
            return
        if not self.adapter.is_connected:
            return
        try:
            actions = self.execution.manage()
            report = self.execution.reconcile()
        except Exception as exc:  # noqa: BLE001 - maintenance must not stop the loop
            message = f"maintenance failed: {type(exc).__name__}"
            summary.notes.append(message)
            self.service.heartbeat(self.engine_id, tick=False, error=message)
            logger.warning(
                "Engine position maintenance failed",
                extra={
                    "event": "engine_maintenance_failed",
                    "engine": self.engine_id,
                    "reason": type(exc).__name__,
                },
            )
            return
        if actions:
            summary.notes.append(
                "maintenance: " + ", ".join(f"{item.action}" for item in actions)
            )
        if report["closed_ledger_rows"]:
            summary.notes.append(
                f"reconciled {len(report['closed_ledger_rows'])} closed ledger row(s)"
            )
        status = (
            f"reconciled: {report['open_positions']} open position(s), "
            f"{len(report['unprotected'])} unprotected"
        )
        self.service.record_reconcile(self.engine_id, status)

    # --- policies ------------------------------------------------------
    def _policy_check(self) -> PolicyAction | None:
        """Evaluate the protective policies against this account's own facts."""

        equity = None
        balance = None
        if self.adapter is not None:
            info = self.adapter.refresh_account()
            equity, balance = info.equity, info.balance
        elif self.snapshot is not None:
            payload = self.snapshot()
            equity, balance = payload.get("equity"), payload.get("balance")
        if equity is not None or balance is not None:
            self.daily_state = self.state_service.observe(
                self.account_id, balance=balance, equity=equity
            )

        facts = dict(self.last_facts or {})
        if self.daily_state:
            facts["opening_balance"] = self.daily_state["opening_balance"]
            facts["high_water_equity"] = self.daily_state["high_water_equity"]
            facts.setdefault("day_realized_pnl", self.daily_state["realised_pnl"])
            if facts.get("consecutive_losses") is None:
                facts["consecutive_losses"] = self.daily_state["consecutive_losses"]
        if equity is not None:
            facts["equity"] = equity

        age = None
        last = self.service.get(self.engine_id).get("last_market_data_at")
        if last:
            try:
                moment = datetime.fromisoformat(str(last))
            except ValueError:
                moment = None
            if moment is not None:
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - moment).total_seconds()

        return evaluate_policies(
            facts,
            config=self.config,
            data_age_seconds=age,
            interval_seconds=self.interval_seconds,
            data_failures=self.data_failures,
        )

    def _evaluate(self, symbol: str, timeframe: str, summary: TickSummary) -> None:
        try:
            rows = self.market_data(symbol, timeframe, self.history_limit)
        except BrokerError as exc:
            self.data_failures += 1
            summary.notes.append(f"{symbol} {timeframe}: DATA_UNAVAILABLE ({exc.code})")
            return
        except Exception as exc:  # noqa: BLE001 - a provider failure is data, not a crash
            self.data_failures += 1
            summary.notes.append(
                f"{symbol} {timeframe}: DATA_ERROR ({type(exc).__name__})"
            )
            return
        self.data_failures = 0
        frame = frame_from_rows(rows, symbol=symbol, timeframe=timeframe)
        if len(frame) < getattr(self.strategy, "required_history", 1):
            summary.notes.append(f"{symbol} {timeframe}: NOT_ENOUGH_HISTORY")
            return

        # --- M5: one verdict about this bar series -----------------------------
        # Structural integrity is always judged. Staleness is judged only when the
        # deployment turns it on (DATA_GUARD_STALENESS), because a backfill or a replay
        # legitimately carries old bars and would otherwise be refused every tick.
        from datetime import datetime as _datetime
        from datetime import timezone as _timezone

        verdict = self.data_guard.evaluate(
            symbol=symbol,
            timeframe=timeframe,
            frame=frame,
            now=(
                _datetime.now(_timezone.utc)
                if getattr(self.config, "data_guard_staleness_enabled", False)
                else None
            ),
        )
        self.last_data_verdict = verdict
        if not verdict.ok:
            summary.notes.append(
                f"{symbol} {timeframe}: {verdict.code} ({verdict.message})"
            )
            return

        summary.market_data = True

        prepared = self.strategy.prepare(frame)
        signal = self.strategy.evaluate(prepared, len(prepared) - 1)
        summary.ticks += 1
        if signal is None:
            return
        from app.execution.signals import enrich_signal

        signal = enrich_signal(
            signal, account_id=self.account_id, timeframe=timeframe
        )
        self._persist_signal(signal)
        summary.signals += 1
        summary.outcomes.append(self._act(signal, symbol, timeframe, summary))

    def _act(
        self,
        signal: TradeSignal,
        symbol: str,
        timeframe: str,
        summary: TickSummary,
    ) -> dict[str, Any]:
        base = {
            "symbol": symbol,
            "timeframe": timeframe,
            "signal": signal.to_dict(),
        }
        if self.session_check is not None:
            allowed, reason = self.session_check()
            if not allowed:
                return {**base, "status": "blocked", "code": "SESSION", "message": reason}
        if self.entries_blocked:
            return {
                **base,
                "status": "blocked",
                "code": "ENTRIES_BLOCKED",
                "message": self.block_reason,
            }

        if not self.executes:
            # No adapter and no execution engine: the mode is `disabled`, or the
            # factory refused one. The signal is recorded, and the message names
            # the mode rather than implying a paper fill.
            return {
                **base,
                "status": "recorded",
                "code": "NO_EXECUTION",
                "message": (
                    f"execution_mode is {self.mode}: the signal was recorded and "
                    "nothing was executed"
                ),
            }

        quote = self.adapter.quote(symbol)
        context, facts = build_context(
            self.adapter,
            symbol=symbol,
            spread_pips=quote.spread_pips(self.adapter.instrument(symbol)),
            peak_equity=self.peak_equity,
            config=self.config,
            daily_state=self.daily_state,
        )
        summary.equity = facts["equity"]
        self.last_facts = facts
        if facts.get("history_available", False):
            self.state_service.record_pnl(
                self.account_id,
                realised_pnl=facts.get("day_realized_pnl"),
                trades_closed=context.trades_today,
                consecutive_losses=facts.get("consecutive_losses"),
            )
        if facts["equity"]:
            self.peak_equity = self.service.record_peak(self.engine_id, facts["equity"])
        if not facts.get("history_available", True):
            return {
                **base,
                "status": "blocked",
                "code": "PNL_UNKNOWN",
                "message": (
                    "realised P&L could not be read, so the daily and weekly loss "
                    "limits cannot be checked"
                ),
            }

        if self.cycle_supervisor is not None:
            supervised = self._act_supervised(signal, symbol, timeframe, context, summary)
            if supervised is not None:
                return {**base, **supervised}

        outcome = self.execution.execute(
            signal, context=context, timeframe=timeframe
        )
        if outcome.order_submitted:
            summary.submitted += 1
        elif outcome.status == "rejected":
            summary.rejected += 1
        return {**base, **outcome.to_dict()}

    def _act_supervised(
        self,
        signal: TradeSignal,
        symbol: str,
        timeframe: str,
        context,
        summary: TickSummary,
    ) -> dict[str, Any] | None:
        """Run this signal through the supervised cycle (M7).

        The gate is evaluated **once**, here, so the token can bind the size the gate
        produced; the executor then submits that decision instead of re-deriving it.
        A supervisor that refuses at any stage returns a blocked outcome and nothing
        reaches the broker.
        """

        from app.execution.account_engine import deterministic_client_order_id
        from app.execution.supervisor import CycleRequest

        decision = self.execution.decide(signal, context)
        if not decision.approved:
            summary.rejected += 1
            return {
                "status": "blocked",
                "code": decision.display_code,
                "message": "; ".join(decision.reasons) or "the risk gate refused the signal",
            }

        request = CycleRequest(
            account_id=self.account_id,
            broker=self.adapter.name,
            environment=self.mode,
            instrument=symbol,
            direction=signal.direction,
            volume=float(decision.lots),
            client_order_id=deterministic_client_order_id(
                account_id=self.account_id,
                signal=signal,
                timeframe=timeframe,
                strategy=self.execution.strategy,
            ),
            stop_price=signal.stop_price,
            target_price=signal.target_price,
            reference_price=signal.entry_price,
            planned_loss=float(decision.planned_loss),
            instrument_spec=self.adapter.instrument(symbol),
            evidence={
                "engine_id": self.engine_id,
                "strategy": self.execution.strategy,
                "timeframe": timeframe,
                "bar_time": str(getattr(signal, "bar_time", "")),
            },
        )

        def data_stage() -> Any:
            #: The guard's verdict for this bar series (M5), produced in ``_evaluate``
            #: before the strategy ran. A tick that reached here has a PASS verdict,
            #: so this reports the adjudicator's own answer rather than a second
            #: opinion assembled at the last moment.
            verdict = self.last_data_verdict
            if verdict is None:
                return ("DATA_MISSING", "no data verdict was produced for this tick")
            if not verdict.ok:
                return (verdict.code, verdict.message)
            return None


        captured: dict[str, Any] = {}

        def execution_stage(_proposal: Any, token: Any) -> Any:
            outcome = self.execution.execute(
                signal,
                context=context,
                timeframe=timeframe,
                decision=decision,
                authorised_volume=float(getattr(token, "volume", decision.lots)),
                authorisation=token,
            )
            captured["outcome"] = outcome
            if outcome.order_submitted:
                summary.submitted += 1
                return outcome.to_dict()
            if outcome.status == "rejected":
                summary.rejected += 1
            #: The executor's own refusal is the cycle's refusal. Returning the plain
            #: dict here would let the cycle report "executed" for an order the broker
            #: never saw, because a mapping without an ``ok`` flag reads as a pass.
            return (
                outcome.code or "EXECUTION_REFUSED",
                outcome.message or f"the execution stage returned {outcome.status}",
            )

        agent_stages: dict[str, Any] = {}
        if self.agent_reviewer is not None:
            agent_stages = self._agent_stages(signal, symbol, timeframe, context, request)

        cycle = self.cycle_supervisor.run(
            request,
            data=data_stage,
            proposal=lambda _req: signal,
            risk=lambda _proposal: decision,
            execute=execution_stage,
            scout=agent_stages.get("scout"),
            analyst=agent_stages.get("analyst"),
            skeptic=agent_stages.get("skeptic"),
        )
        detail = {"cycle": cycle.to_dict(), "decision": decision.to_dict()}
        if cycle.status != "executed":
            summary.rejected += 1
            #: A blocked, timed-out or errored cycle reports the cycle's vocabulary:
            #: there is no execution outcome to describe.
            return {**cycle.to_dict(), **detail}

        #: On success the execution status stays the primary answer (a simulated terminal
        #: fills, a broker acknowledges) and the cycle rides alongside it, so existing
        #: callers keep working and a console can still show where the order came from.
        outcome = captured.get("outcome")
        if outcome is None:  # pragma: no cover - the stage always sets it on success
            return {**cycle.to_dict(), **detail}
        return {**outcome.to_dict(), **detail}

    def _agent_stages(
        self,
        signal: TradeSignal,
        symbol: str,
        timeframe: str,
        context,
        request: Any,
    ) -> dict[str, Any]:
        """Build the three agent stages from facts this tick already measured.

        The proposal is the strategy's own plan, not something an agent invents; the
        observations are the quote and risk context the worker has in hand. If any of
        it is missing, the agent stage still runs and its contract refuses — the
        supervisor stops the cycle rather than treating silence as approval.
        """

        from app.agents.contracts import EvidenceRef
        from app.intelligence.review import AgentReviewer

        reviewer = self.agent_reviewer
        if not isinstance(reviewer, AgentReviewer):  # pragma: no cover - defensive
            return {}

        bar_time = getattr(signal, "bar_time", None)
        evidence = (
            EvidenceRef(source="strategy", ref=f"{symbol}:{timeframe}", as_of=bar_time),
        )
        proposal = {
            "instrument": symbol,
            "timeframe": timeframe,
            "direction": signal.direction,
            "entry_price": float(signal.entry_price),
            "stop_price": float(signal.stop_price),
            "target_price": float(signal.target_price),
            "strategy": self.execution.strategy,
            #: A strategy's own confidence when it publishes one; otherwise a neutral
            #: value is recorded rather than an invented one. SKEPTIC's overconfidence
            #: check ignores the neutral case.
            "confidence": (
                float(signal.confidence)
                if getattr(signal, "confidence", None) is not None
                else 0.5
            ),
            "reasons": list(getattr(signal, "reasons", ()) or ()),
            "invalidations": [],
            "evidence": [ref.model_dump(mode="json") for ref in evidence],
        }
        observations = {
            "spread_pips": float(getattr(context, "spread_pips", 0.0) or 0.0),
            "max_spread_pips": getattr(self.config, "max_spread_pips", None),
            "atr": float(getattr(signal, "atr", 0.0) or 0.0),
            "history_bars": int(self.history_limit),
            "session_open": getattr(context, "session_ok", None),
            "quote_age_minutes": getattr(context, "quote_age_minutes", None),
            "account_id": self.account_id,
            "engine_id": self.engine_id,
        }
        return reviewer.stages(
            cycle_id=str(request.evidence.get("cycle_id") or request.client_order_id),
            account_id=self.account_id,
            broker=request.broker,
            environment=request.environment,
            instrument=symbol,
            timeframe=timeframe,
            observations=observations,
            proposal=proposal,
            evidence=evidence,
            generated_at=bar_time,
        )


