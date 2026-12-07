"""Position sizing in account currency.

Sizing is deterministic and configuration driven.  Conversion rates are
static configuration values (not live quotes); they exist so that paper
accounts denominated in KES can size USD/JPY-quoted instruments consistently.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from app.config import Settings, settings
from app.market_data.instruments import get_instrument
from app.strategies.base import TradeSignal


@dataclass(frozen=True)
class PositionSize:
    """A sized position together with the risk it can actually lose.

    ``risk_amount`` is the *budget* the account allows for the trade
    (``equity * risk_per_trade_pct``).  ``planned_loss`` is the worst case the
    sized position can lose if the stop is hit, **including** the costs that
    are paid on top of the stop distance (spread and round-trip commission).
    Sizing always keeps ``planned_loss <= risk_amount``; the budget is never
    spent twice and a trade that cannot fit inside it is rejected rather than
    opened oversized.
    """

    lots: float
    risk_amount: float
    stop_distance: float
    stop_pips: float
    pip_value_per_lot: float
    notional: float
    rejected_reason: str | None = None
    stop_risk: float = 0.0
    costs_per_lot: float = 0.0
    cost_amount: float = 0.0
    planned_loss: float = 0.0

    @property
    def valid(self) -> bool:
        return self.rejected_reason is None and self.lots > 0

    @property
    def risk_budget(self) -> float:
        """Explicit alias for the configured per-trade budget."""

        return self.risk_amount

    @property
    def max_loss_ratio(self) -> float:
        """``planned_loss`` as a fraction of the budget (never above 1)."""

        if self.risk_amount <= 0:
            return 0.0
        return round(self.planned_loss / self.risk_amount, 6)

    def to_dict(self) -> dict:
        payload = asdict(self)
        for key in (
            "lots",
            "risk_amount",
            "stop_distance",
            "stop_pips",
            "pip_value_per_lot",
            "notional",
            "stop_risk",
            "costs_per_lot",
            "cost_amount",
            "planned_loss",
        ):
            payload[key] = round(float(payload[key]), 6)
        payload["risk_budget"] = round(float(self.risk_budget), 6)
        payload["max_loss_ratio"] = self.max_loss_ratio
        payload["valid"] = self.valid
        return payload


def quote_to_usd_rate(quote_currency: str, config: Settings | None = None) -> float:
    cfg = config or settings
    quote = quote_currency.upper()
    if quote == "USD":
        return 1.0
    if quote == "JPY":
        return 1.0 / cfg.usd_jpy
    if quote == "CHF":
        return 1.0 / cfg.usd_chf
    if quote == "CAD":
        return 1.0 / cfg.usd_cad
    raise ValueError(f"No USD conversion configured for {quote_currency}")


def usd_to_account_rate(config: Settings | None = None) -> float:
    cfg = config or settings
    if cfg.account_currency == "USD":
        return 1.0
    if cfg.account_currency == "KES":
        return cfg.usd_kes
    raise ValueError(f"Unsupported account currency {cfg.account_currency}")


def quote_to_account_rate(symbol: str, config: Settings | None = None) -> float:
    cfg = config or settings
    instrument = get_instrument(symbol)
    return quote_to_usd_rate(instrument.quote, cfg) * usd_to_account_rate(cfg)


def pip_value_per_lot(symbol: str, config: Settings | None = None) -> float:
    """Value of one pip for one standard lot, in account currency.

    The contract size is the *instrument's*, not one global 100,000: gold trades
    100 ounces a lot, so 100,000 here valued one pip of XAUUSD at $10,000 — a
    thousand times the truth — and sized every gold trade to nothing.
    """

    cfg = config or settings
    instrument = get_instrument(symbol)
    quote_value = instrument.contract_size * instrument.pip_size
    return quote_value * quote_to_account_rate(symbol, cfg)


def size_position(
    signal: TradeSignal,
    equity: float,
    config: Settings | None = None,
    *,
    costs_per_lot: float = 0.0,
) -> PositionSize:
    """Calculate lot size from the configured risk budget and stop distance.

    ``costs_per_lot`` is the round-trip cost that is charged on top of the stop
    distance (spread plus commission, in account currency, per lot).  It is
    part of the risk calculation: a stop-out loses the stop distance *and* the
    costs, so sizing on the stop distance alone would breach the budget.
    """

    cfg = config or settings
    instrument = get_instrument(signal.symbol)

    stop_distance = abs(float(signal.entry_price) - float(signal.stop_price))
    pip_value = pip_value_per_lot(signal.symbol, cfg)
    risk_amount = max(0.0, float(equity)) * cfg.risk_per_trade_pct / 100.0
    costs_per_lot = max(0.0, float(costs_per_lot))

    if stop_distance <= 0:
        return PositionSize(
            0.0, risk_amount, 0.0, 0.0, pip_value, 0.0, "stop distance is zero"
        )
    if risk_amount <= 0:
        return PositionSize(0.0, 0.0, stop_distance, 0.0, pip_value, 0.0, "equity too small")

    stop_pips = stop_distance / instrument.pip_size
    stop_risk_per_lot = stop_pips * pip_value
    per_lot_loss = stop_risk_per_lot + costs_per_lot
    if per_lot_loss <= 0:  # pragma: no cover - defensive
        return PositionSize(
            0.0, risk_amount, stop_distance, stop_pips, pip_value, 0.0, "invalid pip value"
        )

    raw_lots = risk_amount / per_lot_loss
    steps = math.floor(raw_lots / cfg.lot_step + 1e-9)
    lots = round(steps * cfg.lot_step, 2)

    if lots > cfg.max_lot_size:
        lots = cfg.max_lot_size
    if lots < cfg.min_lot_size:
        return PositionSize(
            0.0,
            risk_amount,
            stop_distance,
            stop_pips,
            pip_value,
            0.0,
            (
                f"calculated size {raw_lots:.5f} lots is below the {cfg.min_lot_size} "
                "minimum for the configured risk budget"
            ),
            costs_per_lot=costs_per_lot,
        )

    stop_risk = lots * stop_risk_per_lot
    cost_amount = lots * costs_per_lot
    planned_loss = stop_risk + cost_amount
    # Rounding must never push the planned loss above the budget: one lot step
    # down is always enough because the step was floored above.
    if planned_loss > risk_amount + 1e-9 and lots > cfg.min_lot_size:
        lots = round(lots - cfg.lot_step, 2)
        stop_risk = lots * stop_risk_per_lot
        cost_amount = lots * costs_per_lot
        planned_loss = stop_risk + cost_amount

    notional = lots * instrument.contract_size * float(signal.entry_price)
    return PositionSize(
        lots=lots,
        risk_amount=round(risk_amount, 2),
        stop_distance=stop_distance,
        stop_pips=round(stop_pips, 2),
        pip_value_per_lot=round(pip_value, 6),
        notional=round(notional, 2),
        stop_risk=round(stop_risk, 4),
        costs_per_lot=round(costs_per_lot, 6),
        cost_amount=round(cost_amount, 4),
        planned_loss=round(planned_loss, 4),
    )
