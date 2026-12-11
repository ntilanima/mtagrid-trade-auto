from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.config import Settings
from app.risk.gate import (
    GATE_STATUSES,
    STATUS_APPROVED,
    STATUS_BLOCKED,
    STATUS_NO_SIGNAL,
    RiskContext,
    evaluate_signal,
)
from app.risk.sizing import pip_value_per_lot, quote_to_account_rate, size_position
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2025, 6, 2, 10, tzinfo=timezone.utc)


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_currency="USD",
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        daily_loss_limit_pct=1.0,
        max_daily_trades=10,
        max_open_positions=3,
        max_open_risk_pct=2.0,
        min_reward_risk=1.5,
        max_spread_pips=2.0,
    )
    values.update(overrides)
    return Settings(**values)


def make_signal(direction: str = "BUY", **overrides) -> TradeSignal:
    entry = overrides.pop("entry_price", 1.10000)
    stop = overrides.pop("stop_price", entry - 0.0045)
    target = overrides.pop("target_price", entry + 0.0090)
    values = dict(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction=direction,
        bar_time=BAR_TIME,
        entry_price=entry,
        stop_price=stop,
        target_price=target,
        atr=0.0030,
        rsi=55.0,
        adx=28.0,
        reasons=("unit-test",),
    )
    values.update(overrides)
    return TradeSignal(**values)


def context(**overrides) -> RiskContext:
    values = dict(equity=10_000, starting_balance=10_000, spread_pips=0.5)
    values.update(overrides)
    return RiskContext(**values)


def test_pip_value_in_account_currency():
    config = make_config()
    assert pip_value_per_lot("EURUSD", config) == pytest.approx(10.0)
    assert pip_value_per_lot("USDJPY", config) == pytest.approx(100_000 * 0.01 / config.usd_jpy)
    assert quote_to_account_rate("EURUSD", config) == 1.0

    kes = make_config(account_currency="KES", account_balance=500_000)
    assert pip_value_per_lot("EURUSD", kes) == pytest.approx(10.0 * kes.usd_kes)


def test_gold_is_priced_on_its_own_contract_size():
    """XAUUSD is 100 ounces a lot at a 0.10 pip, so one pip is $10.

    The fallback used to multiply a global 100,000 by the pip size, which valued
    one gold pip at $10,000 and sized every gold trade a thousand times too
    large — the reason the contract size now belongs to the instrument.
    """

    config = make_config()
    assert pip_value_per_lot("XAUUSD", config) == pytest.approx(10.0)

    signal = make_signal(
        symbol="XAUUSD",
        entry_price=3_950.0,
        stop_price=3_945.0,
        target_price=3_960.0,
        atr=2.5,
    )
    sizing = size_position(signal, equity=10_000, config=config)
    assert sizing.valid
    # 0.5% of 10,000 = $50 of risk; a $5.00 stop is 50 pips at $10/pip/lot.
    assert sizing.stop_pips == pytest.approx(50.0)
    assert sizing.lots == pytest.approx(0.10)
    # The notional is 100 ounces, not 100,000: 0.10 lots x 100 oz x 3,950.
    assert sizing.notional == pytest.approx(39_500.0)


def test_position_size_respects_risk_budget():
    config = make_config()
    sizing = size_position(make_signal(), equity=10_000, config=config)
    assert sizing.valid
    # 0.5% of 10,000 = 50 USD risk; 45 pips at 10 USD/pip/lot -> 0.11 lots
    assert sizing.lots == pytest.approx(0.11)
    assert sizing.stop_pips == pytest.approx(45.0)
    assert sizing.risk_amount == pytest.approx(50.0)


def test_position_size_caps_at_max_lot():
    config = make_config(max_lot_size=0.20)
    sizing = size_position(make_signal(stop_price=1.09990), equity=1_000_000, config=config)
    assert sizing.lots == pytest.approx(0.20)


def test_position_too_small_is_rejected():
    config = make_config(account_currency="KES", account_balance=5_000)
    sizing = size_position(make_signal(), equity=5_000, config=config)
    assert not sizing.valid
    assert "below the" in (sizing.rejected_reason or "")


def test_gate_approves_valid_signal():
    decision = evaluate_signal(make_signal(), context(), make_config())
    assert decision.approved
    assert decision.codes == ()
    assert decision.lots > 0
    assert "NONE" in decision.execution


def test_gate_blocks_duplicate_symbol_exposure():
    decision = evaluate_signal(
        make_signal(), context(symbol_has_open_position=True), make_config()
    )
    assert not decision.approved
    assert "DUPLICATE_SYMBOL" in decision.codes


def test_gate_blocks_after_daily_loss_limit():
    config = make_config(daily_loss_limit_pct=1.0)
    decision = evaluate_signal(
        make_signal(), context(day_realized_pnl=-150.0), config
    )
    assert not decision.approved
    assert "DAILY_LOSS_LIMIT" in decision.codes


def test_gate_blocks_trade_cap_and_open_positions():
    config = make_config(max_daily_trades=5, max_open_positions=2)
    decision = evaluate_signal(
        make_signal(), context(trades_today=5, open_positions=2), config
    )
    assert not decision.approved
    assert "MAX_DAILY_TRADES" in decision.codes
    assert "MAX_OPEN_POSITIONS" in decision.codes


def test_gate_blocks_poor_reward_risk_and_wide_spread():
    signal = make_signal(target_price=1.10100)  # 0.22R
    decision = evaluate_signal(signal, context(spread_pips=5.0), make_config())
    assert not decision.approved
    assert "REWARD_RISK" in decision.codes
    assert "SPREAD" in decision.codes


def test_gate_blocks_when_safe_mode_is_broken():
    broken = make_config().model_copy(update={"live_trading_enabled": True})
    decision = evaluate_signal(make_signal(), context(), broken)
    assert not decision.approved
    assert "SAFE_MODE" in decision.codes


def test_gate_without_signal():
    decision = evaluate_signal(None, context(), make_config())
    assert not decision.approved
    assert "SIGNAL_PRESENT" in decision.codes
    assert decision.to_dict()["execution"].startswith("NONE")


# --- audit regressions: gate status, risk budget -------------------------
def test_gate_without_signal_is_reported_as_no_signal_not_signal_present():
    """A missing setup must never masquerade as the "SIGNAL_PRESENT" check name."""

    decision = evaluate_signal(None, context(), make_config())
    payload = decision.to_dict()

    assert not decision.approved
    assert decision.status == STATUS_NO_SIGNAL
    assert payload["status"] == "NO_SIGNAL"
    assert payload["display_code"] == "NO_SIGNAL"
    assert payload["sizing"] is None
    assert payload["lots"] == 0.0
    # The failed audit check stays in the trail, but it is not the display code.
    assert decision.checks["SIGNAL_PRESENT"] is False
    assert "NO_SIGNAL" in GATE_STATUSES


def test_gate_status_distinguishes_approval_from_a_blocked_setup():
    approved = evaluate_signal(make_signal(), context(), make_config())
    assert approved.status == STATUS_APPROVED
    assert approved.display_code == "APPROVED"

    blocked = evaluate_signal(
        make_signal(), context(symbol_has_open_position=True), make_config()
    )
    assert blocked.status == STATUS_BLOCKED
    assert blocked.display_code == "DUPLICATE_SYMBOL"
    assert blocked.display_code != "SIGNAL_PRESENT"


def test_sizing_budgets_spread_and_commission_inside_the_risk_budget():
    """Stop distance alone is not the risk: costs must fit in the budget too."""

    config = make_config(
        account_balance=5_000,
        risk_per_trade_pct=0.25,  # 12.50 per trade
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=3.5,
    )
    budget = 5_000 * 0.25 / 100.0
    signal = make_signal(entry_price=1.10000, stop_price=1.09950)  # 5 pips

    costs_per_lot = 1.0 * pip_value_per_lot("EURUSD", config) + 2 * 3.5
    sizing = size_position(signal, 5_000, config, costs_per_lot=costs_per_lot)

    assert sizing.valid
    assert sizing.risk_budget == pytest.approx(budget)
    assert sizing.costs_per_lot == pytest.approx(costs_per_lot)
    assert sizing.planned_loss == pytest.approx(
        sizing.stop_risk + sizing.cost_amount, abs=1e-6
    )
    assert sizing.planned_loss > sizing.stop_risk  # costs are actually included
    assert sizing.planned_loss <= budget + 1e-9
    assert sizing.max_loss_ratio <= 1.0

    # Sizing on the stop distance alone would have produced a larger position
    # whose stop-out plus costs exceeds the budget.
    naive = size_position(signal, 5_000, config)
    naive_loss = naive.stop_risk + naive.lots * costs_per_lot
    assert naive_loss > budget


def test_planned_loss_never_exceeds_the_budget_across_a_matrix_of_inputs():
    for equity in (500, 5_000, 10_000, 85_800):
        for stop_pips in (3, 5, 21.45, 45, 120):
            for costs_per_lot in (0.0, 8.5, 17.0, 250.0):
                config = make_config(
                    account_balance=equity, risk_per_trade_pct=0.25, lot_step=0.01
                )
                signal = make_signal(
                    entry_price=1.10000, stop_price=1.10000 - stop_pips * 0.0001
                )
                sizing = size_position(
                    signal, equity, config, costs_per_lot=costs_per_lot
                )
                budget = equity * 0.25 / 100.0
                if sizing.valid:
                    assert sizing.planned_loss <= budget + 1e-6, (
                        equity,
                        stop_pips,
                        costs_per_lot,
                        sizing,
                    )
                    assert sizing.max_loss_ratio <= 1.0 + 1e-9


def test_gate_reports_planned_loss_and_refuses_when_costs_break_the_budget():
    config = make_config(
        account_balance=5_000,
        risk_per_trade_pct=0.25,
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=3.5,
    )
    signal = make_signal(entry_price=1.10000, stop_price=1.09950)

    decision = evaluate_signal(signal, context(equity=5_000, starting_balance=5_000), config)
    assert decision.approved, decision.reasons
    assert decision.planned_loss <= 5_000 * 0.25 / 100.0 + 1e-9
    payload = decision.to_dict()
    assert payload["sizing"]["planned_loss"] == pytest.approx(decision.planned_loss)
    assert payload["planned_loss"] == pytest.approx(decision.planned_loss)

    # Costs so large that even the minimum lot cannot fit the budget must be
    # refused, never silently opened oversized.
    expensive = make_config(
        account_balance=5_000,
        risk_per_trade_pct=0.25,
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=1_000.0,
    )
    refused = evaluate_signal(signal, context(equity=5_000, starting_balance=5_000), expensive)
    assert not refused.approved
    assert "POSITION_SIZE" in refused.codes
    assert refused.lots == 0.0
    assert refused.planned_loss == 0.0


def test_a_stop_tighter_than_the_minimum_is_refused():
    """A tick-sized stop is noise, not a risk plan, however it sizes."""

    config = make_config(min_stop_pips=3.0)
    signal = make_signal(entry_price=1.10000, stop_price=1.09990)

    decision = evaluate_signal(signal, context(), config)

    assert decision.approved is False
    assert "MIN_STOP_DISTANCE" in decision.codes
