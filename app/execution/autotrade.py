"""The one path that turns a closed bar into a broker order.

Before this module existed, ``ExecutionEngine.submit()`` had no production
caller at all: the dashboard could connect a demo account and reconcile it, but
nothing ever generated a signal for the execution layer.  A cycle is therefore
deliberately narrow:

1. ``CTRADER_DEMO_AUTOTRADE_ENABLED`` must be true (its own opt-in gate),
2. the execution authorisation must permit a **demo** order,
3. exactly one broker must be connected and the kill switch released,
4. the candles must be genuine (a synthetic feed is never traded) and fresh,
5. the strategy must return a signal on the newest closed bar,
6. the engine's own risk gate then sizes and validates it as usual.

Nothing here can widen a limit, skip the risk gate or touch a live account: a
refusal returns a reason instead of raising, so the caller can show it.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone

from app.broker.errors import BrokerError
from app.broker.models import ExecutionMode
from app.config import Settings, settings
from app.execution.engine import ExecutionEngine
from app.market_data.instruments import get_instrument
from app.market_data.service import MarketDataService
from app.strategies.base import TradeSignal
from app.strategies.factory import build_strategy

__all__ = ["close_demo_position", "run_cycle", "submit_ticket"]

logger = logging.getLogger(__name__)


def _refusal(reason: str, detail: str, **extra) -> dict:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "executed": False,
        "orders_submitted": 0,
        "reason": reason,
        "detail": detail,
        **extra,
    }


def _agent_gate(
    cfg: Settings,
    engine: ExecutionEngine,
    *,
    broker: str,
    symbol: str,
    timeframe: str,
    signal: TradeSignal,
    bars: int,
) -> dict | None:
    """Run the intelligence agents before the scheduler's order.

    The scheduler submits through the shared engine, which has no supervisor,
    so ``AGENTS_ENABLED`` used to have no effect on cycles it drove. The same
    three stages the supervised worker runs are applied here; a veto, error or
    timeout refuses the cycle and nothing reaches the broker.

    ``None`` means the review passed or was not enabled.
    """

    if not (
        bool(getattr(cfg, "agents_enabled", False))
        and bool(getattr(cfg, "supervised_cycles_enabled", False))
    ):
        return None

    from app.agents.contracts import EvidenceRef
    from app.intelligence.review import AgentReviewer
    from app.market_data.events import build_events_provider

    reviewer = AgentReviewer(cfg, events_provider=build_events_provider(cfg))
    quote = engine.quotes(symbol).get(broker)
    quote_age_minutes: float | None = None
    spread_pips: float | None = None
    if quote is not None:
        quote_age_minutes = max(
            0.0, (datetime.now(timezone.utc) - quote.time).total_seconds() / 60.0
        )
        try:
            spread_pips = quote.spread_pips(
                engine.adapters[broker].instrument(symbol)
            )
        except Exception:  # pragma: no cover - an unknown symbol has no spec
            spread_pips = None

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
        "strategy": signal.strategy,
        #: The strategy publishes no confidence; a neutral value is recorded
        #: rather than an invented one.
        "confidence": 0.5,
        "reasons": list(getattr(signal, "reasons", ()) or ()),
        "invalidations": [],
        "evidence": [ref.model_dump(mode="json") for ref in evidence],
    }
    observations = {
        "spread_pips": spread_pips,
        "max_spread_pips": getattr(cfg, "max_spread_pips", None),
        "atr": float(getattr(signal, "atr", 0.0) or 0.0),
        "history_bars": int(bars),
        "session_open": None,
        "quote_age_minutes": quote_age_minutes,
        "account_id": str(getattr(engine, "account_id", "") or ""),
    }
    #: The agent context caps ``cycle_id`` at 64 characters, so this is a
    #: stable digest rather than a concatenation of the whole description.
    cycle_key = (
        f"autotrade|{signal.strategy}|{symbol}|{timeframe}|"
        f"{bar_time.isoformat() if bar_time else ''}"
    )
    stages = reviewer.stages(
        cycle_id="autotrade:" + hashlib.sha256(cycle_key.encode()).hexdigest()[:16],
        account_id=observations["account_id"],
        broker=broker,
        environment=engine.mode.value,
        instrument=symbol,
        timeframe=timeframe,
        observations=observations,
        proposal=proposal,
        evidence=evidence,
        generated_at=bar_time,
    )
    for name in ("scout", "analyst", "skeptic"):
        try:
            outcome = stages[name]()
        except Exception as exc:  # noqa: BLE001 - an agent fault is a refusal
            return {
                "stage": name,
                "ok": False,
                "code": f"{name.upper()}_ERROR",
                "message": f"the {name} stage failed: {type(exc).__name__}",
            }
        if isinstance(outcome, dict) and outcome.get("ok") is False:
            return {"stage": name, **outcome}
    return None


def _persist_signal(
    session,
    *,
    signal: TradeSignal,
    cfg: Settings,
    broker: str,
    source: str,
) -> None:
    """Record the signal the cycle acted on.

    The execution ledger answers "what was sent"; this table answers "what was
    seen". It used to stay empty for scheduler cycles because only research
    paths wrote it. A duplicate bar is expected (the same closed bar is
    evaluated every tick) and is not an error.
    """

    if session is None:
        return

    try:
        from app.execution.signals import persist_signal

        persist_signal(
            session,
            signal=signal,
            config=cfg,
            source=source,
            execution="AUTOTRADE",
        )
        session.commit()
    except Exception as exc:  # noqa: BLE001 - the trade does not depend on this
        try:
            session.rollback()
        except Exception:  # noqa: BLE001 - a broken session must not fail the trade
            pass
        logger.warning(
            "Signal could not be persisted",
            extra={"event": "signal_persist_failed", "reason": type(exc).__name__},
        )


def run_cycle(
    engine: ExecutionEngine,
    session,
    *,
    broker: str | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
    limit: int | None = None,
    config: Settings | None = None,
) -> dict:
    """Evaluate one closed bar and, if everything agrees, submit one signal."""

    cfg = config or settings
    if not cfg.ctrader_demo_autotrade_enabled:
        return _refusal(
            "AUTOTRADE_DISABLED",
            "CTRADER_DEMO_AUTOTRADE_ENABLED is false: no signal is generated "
            "and no order can be sent",
        )

    try:
        engine.authorisation.require(ExecutionMode.DEMO)
    except BrokerError as exc:
        return _refusal(exc.code, str(exc))

    if broker is None:
        # One broker per cycle keeps a single quote path for the signal. A
        # caller that already knows its target (the scheduler, which works from
        # the account scopes) names it instead.
        names = sorted(engine.adapters)
        if len(names) != 1:
            return _refusal(
                "BROKER_REQUIRED",
                f"a cycle needs exactly one connected broker; connected: {names}",
            )
        broker = names[0]
    else:
        broker = str(broker).strip().lower()
        if broker not in engine.adapters:
            return _refusal(
                "BROKER_NOT_CONFIGURED",
                f"{broker} is not one of the adapters this routing built "
                f"({sorted(engine.adapters)})",
            )
    adapter = engine.adapters[broker]
    if not adapter.is_connected:
        return _refusal(
            "BROKER_NOT_CONNECTED",
            "connect the broker before running a cycle; nothing is guessed from "
            "configuration",
        )
    if engine.halted:
        return _refusal(
            "KILL_SWITCH", f"trading is halted ({engine.halt_reason or 'manual'})"
        )

    symbol = (symbol or cfg.default_symbol).strip().upper()
    timeframe = (timeframe or cfg.default_timeframe).strip().upper()
    if symbol not in cfg.symbol_list:
        return _refusal("UNSUPPORTED_SYMBOL", f"{symbol} is not in SYMBOLS")
    if timeframe not in cfg.timeframe_list:
        return _refusal("UNSUPPORTED_TIMEFRAME", f"{timeframe} is not in TIMEFRAMES")

    market = MarketDataService(session, cfg)
    bundle = market.get_candles(symbol, timeframe, limit=int(limit or 400))
    frame = bundle.frame
    if bundle.is_synthetic:
        # A simulated feed is a labelled research artefact, never a trading
        # input: trading it would attach the broker to invented prices.
        return _refusal(
            "SYNTHETIC_DATA",
            f"the {bundle.source} feed is simulated; a broker order needs "
            "genuine market data",
            broker=broker,
            provider=bundle.source,
        )

    age = bundle.quality.get("last_bar_age_minutes")
    allowed = cfg.max_bar_age_minutes(timeframe)
    if age is not None and float(age) > allowed:
        #: ``get_candles`` only syncs when the stored series is more than two
        #: bars old, so a series between the trading limit and that threshold
        #: was served stale and the cycle refused. Ask for a refresh once, then
        #: judge the refreshed age; a failed refresh is still a refusal below.
        try:
            market.sync(symbol, timeframe, limit=int(limit or 400))
            bundle = market.get_candles(
                symbol, timeframe, limit=int(limit or 400), auto_sync=False
            )
            frame = bundle.frame
            age = bundle.quality.get("last_bar_age_minutes")
        except Exception as exc:  # noqa: BLE001 - the stale gate below decides
            logger.warning(
                "Market data refresh failed before the cycle",
                extra={
                    "event": "autotrade_refresh_failed",
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "reason": type(exc).__name__,
                },
            )
    if bundle.is_synthetic:
        return _refusal(
            "SYNTHETIC_DATA",
            f"the {bundle.source} feed is simulated; a broker order needs "
            "genuine market data",
            broker=broker,
            provider=bundle.source,
        )
    if age is None:
        return _refusal(
            "STALE_DATA", "the newest closed bar has no measurable age", broker=broker
        )
    if float(age) > allowed:
        return _refusal(
            "STALE_DATA",
            f"the newest {timeframe} bar is {float(age):.1f} minutes old, above "
            f"the {allowed:.0f}-minute limit",
            broker=broker,
            last_bar_age_minutes=float(age),
            max_age_minutes=allowed,
        )

    strategy = build_strategy()
    if len(frame) <= strategy.required_history + 1:
        return _refusal(
            "INSUFFICIENT_HISTORY",
            f"{len(frame)} bars is not enough for the strategy's "
            f"{strategy.required_history}-bar warm-up",
            broker=broker,
        )
    signal = strategy.evaluate(strategy.prepare(frame))
    if signal is not None:
        #: Attach the identity and validity window before review, persistence
        #: or submission: an unnamed plan cannot be audited, and a plan with no
        #: expiry can be executed long after the bar it came from.
        from app.execution.signals import enrich_signal

        signal = enrich_signal(signal, timeframe=timeframe)
    if signal is None:
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "executed": False,
            "orders_submitted": 0,
            "reason": "NO_SIGNAL",
            "detail": "the strategy returned no entry on the newest closed bar",
            "broker": broker,
            "symbol": symbol,
            "timeframe": timeframe,
            "last_bar_age_minutes": float(age),
        }

    veto = _agent_gate(
        cfg,
        engine,
        broker=broker,
        symbol=symbol,
        timeframe=timeframe,
        signal=signal,
        bars=len(frame),
    )
    if veto is not None:
        logger.info(
            "Agent review refused the autotrade cycle",
            extra={"event": "agent_veto", "stage": veto.get("stage"), "code": veto.get("code")},
        )
        return _refusal(
            str(veto.get("code") or "AGENT_VETO"),
            str(veto.get("message") or "the agent review refused the cycle"),
            broker=broker,
            symbol=symbol,
            timeframe=timeframe,
            agent=veto,
        )

    _persist_signal(
        session, signal=signal, cfg=cfg, broker=broker, source=bundle.source
    )

    report = engine.submit(signal)
    payload = report.to_dict()
    payload.update(
        {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "executed": True,
            "orders_submitted": len(report.results),
            "reason": "SUBMITTED" if report.accepted else "REJECTED",
            "broker": broker,
            "symbol": signal.symbol,
            "timeframe": signal.timeframe,
            "signal": {
                "strategy": signal.strategy,
                "direction": signal.direction,
                "bar_time": signal.bar_time.isoformat(),
                "entry_price": signal.entry_price,
                "stop_price": signal.stop_price,
                "target_price": signal.target_price,
            },
            "last_bar_age_minutes": float(age),
        }
    )
    logger.info(
        "Autotrade cycle submitted a signal",
        extra={
            "event": "autotrade_cycle",
            "broker": broker,
            "symbol": signal.symbol,
            "accepted": report.accepted,
        },
    )
    return payload


#: The word the operator must type to confirm a manual demo action.  A click is
#: not a confirmation; a typed word in a request body is at least deliberate.
CONFIRMATION_WORD = "demo"

#: A ticket that is absurdly wide is almost always a typo, not a plan.
MAX_STOP_PIPS = 500.0


def _connected_broker(engine: ExecutionEngine) -> tuple[str, object] | dict:
    """The single connected adapter, or a refusal payload."""

    names = sorted(engine.adapters)
    if len(names) != 1:
        return _refusal(
            "BROKER_REQUIRED",
            f"this action needs exactly one connected broker; connected: {names}",
        )
    broker = names[0]
    adapter = engine.adapters[broker]
    if not adapter.is_connected:
        return _refusal(
            "BROKER_NOT_CONNECTED",
            "connect the broker first; nothing is guessed from configuration",
        )
    return broker, adapter


def _confirm(confirmation: str | None) -> dict | None:
    if (confirmation or "").strip().lower() != CONFIRMATION_WORD:
        return _refusal(
            "CONFIRMATION_REQUIRED",
            f'this demo action needs a typed confirmation: send '
            f'"confirmation": "{CONFIRMATION_WORD}"',
        )
    return None


def submit_ticket(
    engine: ExecutionEngine,
    *,
    symbol: str,
    side: str,
    stop_pips: float,
    confirmation: str | None,
    reward_risk: float | None = None,
    config: Settings | None = None,
) -> dict:
    """Send one deliberate **demo** market order with a protective stop.

    This is the operator's manual path.  It does not bypass anything: the
    deployment opt-in, the execution authorisation, the kill switch, the broker
    connection and the whole risk gate all run exactly as they do for a
    strategy signal.  Sizing comes from ``RISK_PER_TRADE_PCT`` against the
    broker's own equity; the operator only chooses direction and stop distance.
    """

    cfg = config or settings
    if not cfg.ctrader_demo_autotrade_enabled:
        return _refusal(
            "AUTOTRADE_DISABLED",
            "CTRADER_DEMO_AUTOTRADE_ENABLED is false: this deployment may not "
            "submit demo orders",
        )
    refused = _confirm(confirmation)
    if refused is not None:
        return refused
    try:
        engine.authorisation.require(ExecutionMode.DEMO)
    except BrokerError as exc:
        return _refusal(exc.code, str(exc))

    target = _connected_broker(engine)
    if isinstance(target, dict):
        return target
    broker, adapter = target
    if engine.halted:
        return _refusal(
            "KILL_SWITCH", f"trading is halted ({engine.halt_reason or 'manual'})"
        )

    symbol = (symbol or "").strip().upper()
    if symbol not in cfg.symbol_list:
        return _refusal("UNSUPPORTED_SYMBOL", f"{symbol} is not in SYMBOLS")
    direction = (side or "").strip().upper()
    if direction not in ("BUY", "SELL"):
        return _refusal("INVALID_SIDE", "side must be BUY or SELL")
    try:
        pips = float(stop_pips)
    except (TypeError, ValueError):
        return _refusal("INVALID_STOP", "stop_pips must be a number")
    if not 0 < pips <= MAX_STOP_PIPS:
        return _refusal(
            "INVALID_STOP", f"stop_pips must be greater than 0 and at most {MAX_STOP_PIPS:g}"
        )
    if pips < cfg.ctrader_demo_min_stop_pips:
        # A tighter stop multiplies the position size.  1 pip on a 0.25% budget
        # is ~0.14 lots, which is not what "1" looks like to an operator.
        return _refusal(
            "STOP_TOO_TIGHT",
            f"a {pips:g} pip stop is below the {cfg.ctrader_demo_min_stop_pips:g} "
            "pip minimum; a stop that tight sizes a position far larger than the "
            "risk budget suggests",
        )

    instrument = get_instrument(symbol)
    try:
        quote = adapter.quote(symbol)
    except BrokerError as exc:
        return _refusal(exc.code, str(exc))

    sign = 1.0 if direction == "BUY" else -1.0
    entry = float(quote.ask if direction == "BUY" else quote.bid)
    digits = max(0, int(instrument.digits))
    stop = round(entry - sign * pips * instrument.pip_size, digits)
    risk = abs(entry - stop)
    if risk <= 0:
        return _refusal(
            "INVALID_STOP",
            "the stop distance rounds to zero at this symbol's precision",
        )
    wanted = max(float(reward_risk or cfg.min_reward_risk), float(cfg.min_reward_risk))
    tick = 10.0 ** -digits
    # The engine re-derives the bracket from a *fresh* quote before it submits,
    # and rounding each leg to the symbol's digits can shift the realised
    # reward/risk by a tick in either direction.  Carrying a two-tick margin
    # means "1.5R" is still >= the 1.5 minimum after that re-derivation, instead
    # of being refused as "1.50 below 1.50".
    target = round(entry + sign * (risk * wanted + 2 * tick), digits)
    for _ in range(25):
        if abs(target - entry) / risk + 1e-12 >= cfg.min_reward_risk:
            break
        target = round(target + sign * tick, digits)

    signal = TradeSignal(
        strategy="manual_demo_ticket",
        symbol=symbol,
        # The risk gate validates the timeframe against the deployment list,
        # so a manual ticket is stamped with the configured default rather
        # than an invented "TICK" value the gate would refuse.
        timeframe=cfg.default_timeframe,
        direction=direction,
        bar_time=datetime.now(timezone.utc).replace(microsecond=0),
        entry_price=entry,
        stop_price=stop,
        target_price=target,
        atr=risk,
        rsi=50.0,
        adx=0.0,
        reasons=(f"operator ticket: {pips:g} pip stop, {wanted:g}R target",),
    )

    try:
        preview = engine.risk_preview(signal, broker=broker)
    except BrokerError as exc:
        return _refusal(exc.code, str(exc))

    if not preview.approved or preview.sizing is None:
        return _refusal(
            "RISK_LIMIT",
            "risk gate blocked the ticket: " + "; ".join(preview.reasons),
            risk={
                "approved": False,
                "codes": list(preview.codes),
                "lots": None,
            },
        )
    ceiling = float(cfg.ctrader_demo_max_ticket_lots)
    if preview.sizing.lots > ceiling + 1e-9:
        # The gate is happy, but the operator asked for a stop that would make a
        # larger position than this deployment allows in one ticket.
        return _refusal(
            "TICKET_TOO_LARGE",
            f"a {pips:g} pip stop would size {preview.sizing.lots:.2f} lots, above "
            f"the {ceiling:g} lot ceiling for a single ticket; widen the stop or "
            "lower the risk budget",
            risk={"approved": True, "lots": preview.sizing.lots},
        )

    try:
        report = engine.submit(signal)
    except BrokerError as exc:
        return _refusal(exc.code, str(exc))

    logger.warning(
        "Manual demo ticket submitted",
        extra={
            "event": "manual_demo_ticket",
            "broker": broker,
            "symbol": symbol,
            "side": direction,
            "stop_pips": pips,
            "accepted": report.accepted,
        },
    )
    payload = report.to_dict()
    payload.update(
        {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "executed": True,
            "reason": "SUBMITTED" if report.accepted else "REJECTED",
            "broker": broker,
            "symbol": symbol,
            "side": direction,
            "stop_pips": pips,
            "reward_risk": round(abs(target - entry) / risk, 3),
            "quote": {"bid": quote.bid, "ask": quote.ask},
            "signal": signal.to_dict(),
        }
    )
    return payload


def close_demo_position(
    engine: ExecutionEngine,
    *,
    position_id: str,
    confirmation: str | None,
    broker: str | None = None,
    config: Settings | None = None,
) -> dict:
    """Close one demo position.  Reducing exposure never needs a new opt-in,
    but it still needs the authorisation gate and a typed confirmation."""

    cfg = config or settings
    refused = _confirm(confirmation)
    if refused is not None:
        return refused
    try:
        engine.authorisation.require(ExecutionMode.DEMO)
    except BrokerError as exc:
        return _refusal(exc.code, str(exc))

    name = (broker or "").strip().lower() or (
        sorted(engine.adapters)[0] if len(engine.adapters) == 1 else ""
    )
    if name not in engine.adapters:
        return _refusal("BROKER_REQUIRED", "name the broker that holds the position")
    adapter = engine.adapters[name]
    if not adapter.is_connected:
        return _refusal("BROKER_NOT_CONNECTED", f"{name} is not connected")

    try:
        result = engine.close_position(name, str(position_id))
    except BrokerError as exc:
        return _refusal(exc.code, str(exc))

    logger.warning(
        "Demo position closed by operator",
        extra={
            "event": "manual_demo_close",
            "broker": name,
            "accepted": result.accepted,
        },
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "executed": True,
        "reason": "CLOSED" if result.accepted else "REJECTED",
        "broker": name,
        "result": result.to_dict(),
    }
