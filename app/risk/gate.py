"""Deterministic risk gate.

Every idea must pass this gate before it can be recorded as approved for
paper simulation.  The gate is pure code: no AI component can call it with a
pre-approval flag, and there is no execution path behind it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from app.config import Settings, settings
from app.market_data.instruments import SUPPORTED_SYMBOLS, SUPPORTED_TIMEFRAMES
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
) -> RiskDecision:
    """Apply every risk rule and return an auditable decision."""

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
    check(
        "SPREAD",
        context.spread_pips <= cfg.max_spread_pips,
        f"Spread {context.spread_pips:.1f} pips exceeds the {cfg.max_spread_pips:.1f} limit",
    )

    loss_limit = context.starting_balance * cfg.daily_loss_limit_pct / 100.0
    check(
        "DAILY_LOSS_LIMIT",
        context.day_realized_pnl > -loss_limit,
        f"Daily loss limit reached ({context.day_realized_pnl:.2f} vs -{loss_limit:.2f})",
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
    check(
        "DUPLICATE_SYMBOL",
        not context.symbol_has_open_position,
        f"A paper position is already open on {signal.symbol} {signal.timeframe}",
    )

    # Costs are risk: a stop-out pays the stop distance *plus* the spread and
    # the round-trip commission, so they are budgeted before lots are chosen.
    costs_per_lot = 0.0
    if instrument_supported:
        costs_per_lot = (
            context.spread_pips * pip_value_per_lot(signal.symbol, cfg)
            + 2.0 * cfg.backtest_commission_per_lot
        )
    sizing = size_position(signal, context.equity, cfg, costs_per_lot=costs_per_lot)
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

    approved = not failures
    status = STATUS_APPROVED if approved else STATUS_BLOCKED
    if approved:
        reasons = ["All risk checks passed; paper simulation only"]
    return RiskDecision(
        approved, tuple(failures), tuple(reasons), checks, sizing, status=status
    )
