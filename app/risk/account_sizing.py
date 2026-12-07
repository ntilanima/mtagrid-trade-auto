"""Position sizing from the *broker's* instrument specification.

The research sizer (:func:`app.risk.sizing.size_position`) uses the deployment's
synthetic instrument table and a global lot step.  That is right for paper
research and wrong for a trading account: one broker trades 0.1-lot steps, another
allows 0.001; one lists a 0.5-lot minimum, another 0.01.  Sending a volume the
broker cannot represent is not a rounding detail, it is a refused order.

This module sizes one order for one account from the specification the adapter
reported, and it never widens the risk budget to make the broker's grid fit:

* lots are floored to ``volume_step`` (never rounded up);
* a size below ``volume_min`` is **rejected**, because the smallest trade the
  broker allows would risk more than the per-trade budget;
* a size above ``volume_max`` is capped at the maximum (less risk, never more);
* the pip value comes from the instrument's own ``pip_size`` and
  ``contract_size``, converted into the account currency with the configured FX
  rates.  An unconvertible currency is a rejection, not an assumed rate of 1.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.broker.models import InstrumentSpec
from app.config import Settings, settings
from app.market_data.instruments import get_instrument
from app.risk.sizing import PositionSize, quote_to_usd_rate, usd_to_account_rate
from app.strategies.base import TradeSignal

__all__ = [
    "broker_pip_value",
    "conversion_rate",
    "size_for_instrument",
    "volume_for_step",
]

#: Reasons a broker-fact size can be refused.  They are stable codes because the
#: console and the ledger display them.
BELOW_BROKER_MINIMUM = "BELOW_BROKER_MINIMUM"
ABOVE_BROKER_MAXIMUM = "ABOVE_BROKER_MAXIMUM"
UNSUPPORTED_CURRENCY = "UNSUPPORTED_CURRENCY"
INVALID_SPECIFICATION = "INVALID_SPECIFICATION"


def conversion_rate(
    from_currency: str, to_currency: str, config: Settings | None = None
) -> float:
    """How many ``to_currency`` one ``from_currency`` buys.

    Only the USD crosses the deployment already configures are supported; every
    other pair is refused instead of guessed.
    """

    cfg = config or settings
    source = (from_currency or "").upper()
    target = (to_currency or "").upper()
    if not source or not target:
        raise ValueError("currency is required")
    if source == target:
        return 1.0
    if source == "USD":
        to_usd = 1.0
    else:
        to_usd = quote_to_usd_rate(source, cfg)
    if target == "USD":
        from_usd = 1.0
    else:
        from_usd = usd_to_account_rate(
            cfg.model_copy(update={"account_currency": target})
        )
    return to_usd * from_usd


@dataclass(frozen=True)
class _Quote:
    quote_currency: str
    pip_size: float
    contract_size: float


def _quote_of(symbol: str, instrument: InstrumentSpec | None) -> _Quote:
    if instrument is not None:
        # A broker symbol carries no currency codes; the application table does.
        try:
            app_instrument = get_instrument(symbol)
        except KeyError:
            app_instrument = None
        quote_currency = app_instrument.quote if app_instrument else ""
        return _Quote(quote_currency, instrument.pip_size, instrument.contract_size)
    app_instrument = get_instrument(symbol)
    #: The application table's own contract size, not a 100,000 literal: gold is
    #: 100 ounces a lot, and the fallback path is the one the paper ledger uses.
    return _Quote(app_instrument.quote, app_instrument.pip_size, app_instrument.contract_size)


def broker_pip_value(
    symbol: str,
    instrument: InstrumentSpec | None,
    *,
    account_currency: str,
    config: Settings | None = None,
) -> float:
    """Value of one pip of one lot, in the account's currency."""

    quote = _quote_of(symbol, instrument)
    if not quote.quote_currency:
        raise ValueError(
            f"{symbol} is not in the instrument table, so its quote currency is unknown"
        )
    rate = conversion_rate(quote.quote_currency, account_currency, config)
    return quote.contract_size * quote.pip_size * rate


def volume_for_step(volume: float, step: float, *, digits: int = 2) -> float:
    """Floor ``volume`` to the broker's step (never round a risk up)."""

    if step <= 0:
        return round(float(volume), digits)
    steps = math.floor(float(volume) / step + 1e-9)
    return round(steps * step, max(digits, 2))



def size_for_instrument(
    signal: TradeSignal,
    equity: float,
    costs_per_lot: float = 0.0,
    *,
    instrument: InstrumentSpec,
    account_currency: str,
    config: Settings | None = None,
) -> PositionSize:
    """Size one order for one account, honouring the broker's volume grid."""

    cfg = config or settings
    stop_distance = abs(float(signal.entry_price) - float(signal.stop_price))
    risk_amount = max(0.0, float(equity)) * cfg.risk_per_trade_pct / 100.0
    costs_per_lot = max(0.0, float(costs_per_lot))

    try:
        quote = _quote_of(signal.symbol, instrument)
        if not quote.quote_currency:
            raise ValueError("quote currency unknown")
        rate = conversion_rate(quote.quote_currency, account_currency, cfg)
    except ValueError as exc:
        return PositionSize(
            0.0,
            risk_amount,
            stop_distance,
            0.0,
            0.0,
            0.0,
            f"{UNSUPPORTED_CURRENCY}: {exc}",
        )

    pip_value = quote.contract_size * quote.pip_size * rate
    if stop_distance <= 0:
        return PositionSize(
            0.0, risk_amount, 0.0, 0.0, pip_value, 0.0, "stop distance is zero"
        )
    if risk_amount <= 0:
        return PositionSize(
            0.0, 0.0, stop_distance, 0.0, pip_value, 0.0, "equity too small"
        )
    if instrument.volume_step <= 0:  # pragma: no cover - guarded by the model
        return PositionSize(
            0.0, risk_amount, stop_distance, 0.0, pip_value, 0.0, INVALID_SPECIFICATION
        )

    stop_pips = stop_distance / quote.pip_size
    stop_risk_per_lot = stop_pips * pip_value
    per_lot_loss = stop_risk_per_lot + costs_per_lot
    if per_lot_loss <= 0:  # pragma: no cover - defensive
        return PositionSize(
            0.0, risk_amount, stop_distance, stop_pips, pip_value, 0.0, "invalid pip value"
        )

    raw_lots = risk_amount / per_lot_loss
    lots = volume_for_step(raw_lots, instrument.volume_step)
    capped = False
    if lots > instrument.volume_max:
        lots = instrument.volume_max
        capped = True
    if lots < instrument.volume_min:
        minimum_loss = instrument.volume_min * per_lot_loss
        return PositionSize(
            0.0,
            risk_amount,
            stop_distance,
            round(stop_pips, 2),
            pip_value,
            0.0,
            (
                f"{BELOW_BROKER_MINIMUM}: the broker's minimum {instrument.volume_min} "
                f"lots would risk {minimum_loss:.2f} but the budget is "
                f"{risk_amount:.2f}"
            ),
            costs_per_lot=costs_per_lot,
        )

    stop_risk = lots * stop_risk_per_lot
    cost_amount = lots * costs_per_lot
    planned_loss = stop_risk + cost_amount
    notional = lots * quote.contract_size * float(signal.entry_price)
    reason = None
    if capped:
        reason = (
            f"{ABOVE_BROKER_MAXIMUM}: capped at the broker's {instrument.volume_max} "
            "maximum lot size (less risk than the budget, never more)"
        )
    return PositionSize(
        lots=lots,
        risk_amount=round(risk_amount, 2),
        stop_distance=stop_distance,
        stop_pips=round(stop_pips, 2),
        pip_value_per_lot=round(pip_value, 6),
        notional=round(notional, 2),
        rejected_reason=reason,
        stop_risk=round(stop_risk, 4),
        costs_per_lot=round(costs_per_lot, 6),
        cost_amount=round(cost_amount, 4),
        planned_loss=round(planned_loss, 4),
    )
