"""Deterministic risk gate.

Every idea must pass this gate before it can be recorded as approved for
paper simulation.  The gate is pure code: no AI component can call it with a
pre-approval flag, and there is no execution path behind it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from app.config import Settings, settings
from app.market_data.instruments import (
    SUPPORTED_SYMBOLS,
    SUPPORTED_TIMEFRAMES,
    get_instrument,
)
from app.risk.sizing import PositionSize, pip_value_per_lot, size_position
from app.strategies.base import TradeSignal

EXECUTION_DISABLED = "NONE (research/paper only)"

#: Canonical gate outcomes.  ``NO_SIGNAL`` is deliberately distinct from a
#: blocked setup: there is nothing to approve or reject, the strategy simply had
#: no qualifying setup on the latest closed bar.
STATUS_APPROVED = "APPROVED"
STATUS_BLOCKED = "BLOCKED"
STATUS_NO_SIGNAL = "NO_SIGNAL"
GATE_STATUSES = (STATUS_APPROVED, STATUS_BLOCKED, STATUS_NO_SIGNAL)


@dataclass(frozen=True)
class RiskContext:
    equity: float
    starting_balance: float
    open_positions: int = 0
    open_risk_amount: float = 0.0
    day_realized_pnl: float = 0.0
    trades_today: int = 0
    symbol_has_open_position: bool = False
    spread_pips: float = 0.0
    #: Realised P&L since the start of the current ISO week.  ``None`` means
    #: "not measured by this caller", and the weekly rule is then skipped with
    #: an explicit ``WEEKLY_LOSS_UNKNOWN`` marker in the audit trail.
    week_realized_pnl: float | None = None
    #: Account equity high-water mark, for the drawdown circuit breaker.
    peak_equity: float | None = None
    #: Realised P&L for the current calendar month, from the same ledger.
    month_realized_pnl: float | None = None
    #: Consecutive realised losses, most recent first.
    consecutive_losses: int | None = None
    #: How many positions are already open on this symbol.  When provided it
    #: replaces the legacy boolean duplicate check with a configurable cap.
    symbol_open_count: int | None = None
    #: Result of the optional trading-session filter (None = not evaluated).
    session_ok: bool | None = None
    session_reason: str = ""
    #: Missing-candle count behind the signal, and whether policy blocks on it.
    data_gap_count: int | None = None
    block_on_data_gaps: bool = False
    #: Age of the newest closed bar behind the signal, in minutes.
    bar_age_minutes: float | None = None
    #: Age of the executable quote handed to the gate, in minutes.
    quote_age_minutes: float | None = None
    #: Symbols already open on this account, for currency concentration.
    open_symbols: tuple[str, ...] = ()
    #: Broker-reported margin and leverage.  ``None`` means the caller did not
    #: measure it, and the corresponding rule is then skipped rather than guessed.
    margin_available: float | None = None
    margin_used: float | None = None
    leverage: float | None = None
    #: Distance between the signal's reference price and the executable quote, in
    #: pips.  Also ``None`` when the caller did not measure it.
    estimated_slippage_pips: float | None = None


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    codes: tuple[str, ...]
    reasons: tuple[str, ...]
    checks: dict = field(default_factory=dict)
    sizing: PositionSize | None = None
    execution: str = EXECUTION_DISABLED
    status: str = STATUS_BLOCKED

    @property
    def lots(self) -> float:
        return self.sizing.lots if self.sizing else 0.0

    @property
    def risk_amount(self) -> float:
        return self.sizing.risk_amount if self.sizing else 0.0

    @property
    def planned_loss(self) -> float:
        return self.sizing.planned_loss if self.sizing else 0.0

    @property
    def display_code(self) -> str:
        """Single label for the UI/CSV: never an inverted check name.

        ``NO_SIGNAL`` is shown as-is, an approval shows ``APPROVED`` and a
        rejection shows the first failing rule.
        """

        if self.status == STATUS_NO_SIGNAL:
            return STATUS_NO_SIGNAL
        if self.status == STATUS_APPROVED:
            return STATUS_APPROVED
        return self.codes[0] if self.codes else STATUS_BLOCKED

    def to_dict(self) -> dict:
        return {
            "approved": self.approved,
            "status": self.status,
            "display_code": self.display_code,
            "codes": list(self.codes),
            "reasons": list(self.reasons),
            "checks": self.checks,
            "sizing": self.sizing.to_dict() if self.sizing else None,
            "lots": self.lots,
            "risk_amount": self.risk_amount,
            "planned_loss": self.planned_loss,
            "execution": self.execution,
        }


def evaluate_signal(
    signal: TradeSignal | None,
    context: RiskContext,
    config: Settings | None = None,
    *,
    sizer: Callable[[TradeSignal, float, float], PositionSize] | None = None,
    pip_value: Callable[[str], float] | None = None,
) -> RiskDecision:
    """Apply every risk rule and return an auditable decision.

    ``sizer`` and ``pip_value`` are the per-account hooks (M5).  A trading account
    is sized from *its broker's* volume grid and pip value, not from the research
    defaults; supplying them here keeps one gate, one set of checks and one audit
    trail for paper research and live-adjacent execution alike.  Both default to
    the deployment behaviour, so every existing caller is unchanged.
    """

    cfg = config or settings
    checks: dict[str, bool] = {}
    failures: list[str] = []
    reasons: list[str] = []

    def check(code: str, passed: bool, message: str) -> None:
        checks[code] = bool(passed)
        if not passed:
            failures.append(code)
            reasons.append(message)

    check("SAFE_MODE", cfg.is_safe, "Live trading or execution is enabled; refusing all signals")

    if signal is None:
        # A failed "SIGNAL_PRESENT" check is kept as the audit trail, but the
        # decision status is NO_SIGNAL: there is no setup to approve or reject.
        check("SIGNAL_PRESENT", False, "No qualifying setup on the latest closed bar")
        return RiskDecision(
            False,
            tuple(failures),
            tuple(reasons),
            checks,
            None,
            status=STATUS_NO_SIGNAL,
        )

    instrument_supported = (
        signal.symbol in SUPPORTED_SYMBOLS and signal.timeframe in SUPPORTED_TIMEFRAMES
    )
    check(
        "DIRECTION_VALID",
        signal.direction in ("BUY", "SELL"),
        f"Unsupported direction {signal.direction!r}",
    )
    check(
        "INSTRUMENT_SUPPORTED",
        instrument_supported,
        "Instrument or timeframe is not supported",
    )
    check(
        "REWARD_RISK",
        signal.reward_risk >= cfg.min_reward_risk,
        f"Reward/risk {signal.reward_risk:.2f} is below the {cfg.min_reward_risk:.2f} minimum",
    )
    if instrument_supported:
        instrument = get_instrument(signal.symbol)
        stop_pips = abs(float(signal.entry_price) - float(signal.stop_price)) / float(
            instrument.pip_size
        )
        check(
            "MIN_STOP_DISTANCE",
            stop_pips >= cfg.min_stop_pips,
            (
                f"Stop distance {stop_pips:.2f} pips is below the "
                f"{cfg.min_stop_pips:.2f}-pip minimum"
            ),
        )
    check(
        "SPREAD",
        context.spread_pips <= cfg.max_spread_pips,
        f"Spread {context.spread_pips:.1f} pips exceeds the {cfg.max_spread_pips:.1f} limit",
    )
    if context.estimated_slippage_pips is not None:
        check(
            "SLIPPAGE",
            context.estimated_slippage_pips <= cfg.max_slippage_pips,
            (
                f"Estimated slippage {context.estimated_slippage_pips:.2f} pips "
                f"exceeds the {cfg.max_slippage_pips:.2f} limit"
            ),
        )
    if context.leverage is not None and context.leverage > 0:
        check(
            "LEVERAGE",
            context.leverage <= cfg.max_account_leverage,
            (
                f"Account leverage {context.leverage:.1f} exceeds the "
                f"{cfg.max_account_leverage:.1f} limit"
            ),
        )

    loss_limit = context.starting_balance * cfg.daily_loss_limit_pct / 100.0
    check(
        "DAILY_LOSS_LIMIT",
        context.day_realized_pnl > -loss_limit,
        f"Daily loss limit reached ({context.day_realized_pnl:.2f} vs -{loss_limit:.2f})",
    )
    if context.week_realized_pnl is not None:
        week_limit = context.starting_balance * cfg.weekly_loss_limit_pct / 100.0
        check(
            "WEEKLY_LOSS_LIMIT",
            context.week_realized_pnl > -week_limit,
            (
                f"Weekly loss limit reached ({context.week_realized_pnl:.2f} vs "
                f"-{week_limit:.2f})"
            ),
        )
    if context.peak_equity is not None and context.peak_equity > 0:
        drawdown_pct = max(
            0.0, (context.peak_equity - context.equity) / context.peak_equity * 100.0
        )
        check(
            "MAX_DRAWDOWN",
            drawdown_pct < cfg.max_drawdown_pct,
            f"Drawdown {drawdown_pct:.2f}% reached the {cfg.max_drawdown_pct:.2f}% limit",
        )
    if context.month_realized_pnl is not None:
        month_limit = context.starting_balance * cfg.monthly_loss_limit_pct / 100.0
        check(
            "MONTHLY_LOSS_LIMIT",
            context.month_realized_pnl > -month_limit,
            (
                f"Monthly loss limit reached ({context.month_realized_pnl:.2f} vs "
                f"-{month_limit:.2f})"
            ),
        )
    if context.consecutive_losses is not None:
        check(
            "CONSECUTIVE_LOSSES",
            context.consecutive_losses < cfg.max_consecutive_losses,
            (
                f"{context.consecutive_losses} consecutive losses reached the "
                f"{cfg.max_consecutive_losses} limit"
            ),
        )
    if context.bar_age_minutes is not None:
        max_age = cfg.max_bar_age_minutes(signal.timeframe)
        check(
            "DATA_FRESH",
            context.bar_age_minutes <= max_age,
            (
                f"Newest {signal.timeframe} bar is {context.bar_age_minutes:.0f} minutes "
                f"old (limit {max_age:.0f}); stale data never trades"
            ),
        )
    if context.session_ok is not None:
        check(
            "TRADING_SESSION",
            context.session_ok,
            f"Outside the allowed trading session ({context.session_reason or 'filtered'})",
        )
    if context.block_on_data_gaps:
        gaps = int(context.data_gap_count or 0)
        check(
            "DATA_GAPS",
            gaps == 0,
            f"{gaps} missing candle(s) in the analysed range and the policy blocks on gaps",
        )
    if context.quote_age_minutes is not None:
        check(
            "QUOTE_FRESH",
            context.quote_age_minutes <= cfg.max_quote_age_minutes,
            (
                f"Executable quote is {context.quote_age_minutes:.1f} minutes old "
                f"(limit {cfg.max_quote_age_minutes:.1f})"
            ),
        )
    if context.open_symbols:
        base, quote = signal.symbol[:3].upper(), signal.symbol[3:6].upper()
        cluster = sum(
            1
            for symbol in context.open_symbols
            if base in (symbol[:3].upper(), symbol[3:6].upper())
            or quote in (symbol[:3].upper(), symbol[3:6].upper())
        )
        check(
            "CURRENCY_CONCENTRATION",
            cluster < cfg.max_positions_per_currency,
            (
                f"{cluster} open position(s) already share {base}/{quote}; the "
                f"limit is {cfg.max_positions_per_currency}"
            ),
        )
    check(
        "MAX_DAILY_TRADES",
        context.trades_today < cfg.max_daily_trades,
        f"Daily trade cap reached ({cfg.max_daily_trades})",
    )
    check(
        "MAX_OPEN_POSITIONS",
        context.open_positions < cfg.max_open_positions,
        f"Open position limit reached ({cfg.max_open_positions})",
    )
    if context.symbol_open_count is not None:
        check(
            "MAX_POSITIONS_PER_SYMBOL",
            context.symbol_open_count < cfg.max_positions_per_symbol,
            (
                f"{context.symbol_open_count} position(s) already open on "
                f"{signal.symbol}; the limit is {cfg.max_positions_per_symbol}"
            ),
        )
    else:
        check(
            "DUPLICATE_SYMBOL",
            not context.symbol_has_open_position,
            f"A paper position is already open on {signal.symbol} {signal.timeframe}",
        )

    # Costs are risk: a stop-out pays the stop distance *plus* the spread and
    # the round-trip commission, so they are budgeted before lots are chosen.
    costs_per_lot = 0.0
    if instrument_supported:
        per_pip = (
            pip_value(signal.symbol)
            if pip_value is not None
            else pip_value_per_lot(signal.symbol, cfg)
        )
        costs_per_lot = (
            context.spread_pips * per_pip + 2.0 * cfg.backtest_commission_per_lot
        )
    if sizer is None:
        sizing = size_position(
            signal, context.equity, cfg, costs_per_lot=costs_per_lot
        )
    else:
        sizing = sizer(signal, context.equity, costs_per_lot)
    check(
        "POSITION_SIZE",
        sizing.valid,
        sizing.rejected_reason or "Position size is invalid",
    )

    if sizing.valid:
        max_open_risk = context.equity * cfg.max_open_risk_pct / 100.0
        check(
            "MAX_OPEN_RISK",
            context.open_risk_amount + sizing.planned_loss <= max_open_risk + 1e-9,
            "Total open risk would exceed the configured maximum",
        )
        max_trade_risk = context.equity * cfg.risk_per_trade_pct / 100.0
        check(
            "MAX_TRADE_RISK",
            sizing.planned_loss <= max_trade_risk + 1e-9,
            (
                f"Planned loss {sizing.planned_loss:.2f} (stop {sizing.stop_risk:.2f} "
                f"+ costs {sizing.cost_amount:.2f}) exceeds the {max_trade_risk:.2f} "
                "per-trade budget"
            ),
        )
        if context.margin_available is not None:
            #: Notional / leverage is the broker's required margin for the new
            #: position.  The leverage the broker reports is used when available;
            #: the configured ceiling is a deliberately conservative fallback.
            effective_leverage = (
                float(context.leverage)
                if context.leverage and context.leverage > 0
                else float(cfg.max_account_leverage)
            )
            notional = (
                float(sizing.lots) * float(cfg.contract_size) * float(signal.entry_price)
            )
            required_margin = notional / effective_leverage
            check(
                "MARGIN",
                required_margin <= float(context.margin_available),
                (
                    f"Required margin {required_margin:.2f} exceeds available "
                    f"{float(context.margin_available):.2f}"
                ),
            )

    approved = not failures
    status = STATUS_APPROVED if approved else STATUS_BLOCKED
    if approved:
        reasons = ["All risk checks passed; paper simulation only"]
    return RiskDecision(
        approved, tuple(failures), tuple(reasons), checks, sizing, status=status
    )
