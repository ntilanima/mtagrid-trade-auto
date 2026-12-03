"""Risk-limit tests: daily, weekly, drawdown, streak, concentration, freshness."""

from __future__ import annotations

from datetime import datetime, timezone

from app.config import Settings
from app.market_data.quality import quality_report
from app.market_data.service import MarketDataBundle
from app.paper.service import PaperTradingService
from app.risk.gate import RiskContext, evaluate_signal
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2025, 6, 2, 10, tzinfo=timezone.utc)


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        daily_loss_limit_pct=1.0,
        weekly_loss_limit_pct=3.0,
        max_drawdown_pct=10.0,
        max_consecutive_losses=4,
        max_positions_per_currency=2,
        max_daily_trades=10,
        max_open_positions=3,
        max_open_risk_pct=2.0,
        min_reward_risk=1.5,
        max_spread_pips=2.0,
    )
    values.update(overrides)
    return Settings(**values)


def signal(symbol: str = "EURUSD") -> TradeSignal:
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol=symbol,
        timeframe="H1",
        direction="BUY",
        bar_time=BAR_TIME,
        entry_price=1.1,
        stop_price=1.0955,
        target_price=1.109,
        atr=0.003,
        rsi=55.0,
        adx=28.0,
        reasons=("risk-test",),
    )


def base(**overrides) -> RiskContext:
    values = dict(equity=10_000, starting_balance=10_000)
    values.update(overrides)
    return RiskContext(**values)


def test_the_baseline_context_is_approved():
    decision = evaluate_signal(signal(), base(), make_config())
    assert decision.approved is True, decision.reasons
    assert decision.sizing is not None
    assert decision.sizing.planned_loss <= decision.sizing.risk_amount


def test_a_breached_weekly_limit_blocks_a_new_trade():
    config = make_config()
    limit = 10_000 * config.weekly_loss_limit_pct / 100.0
    decision = evaluate_signal(signal(), base(week_realized_pnl=-limit - 1), config)
    assert decision.approved is False
    assert "WEEKLY_LOSS_LIMIT" in decision.codes


def test_drawdown_from_the_high_water_mark_blocks_a_new_trade():
    config = make_config(max_drawdown_pct=10.0)
    decision = evaluate_signal(signal(), base(equity=8_900, peak_equity=10_000), config)
    assert decision.approved is False
    assert "MAX_DRAWDOWN" in decision.codes


def test_a_losing_streak_blocks_a_new_trade():
    config = make_config(max_consecutive_losses=3)
    decision = evaluate_signal(signal(), base(consecutive_losses=3), config)
    assert decision.approved is False
    assert "CONSECUTIVE_LOSSES" in decision.codes


def test_currency_concentration_blocks_a_correlated_bet():
    config = make_config(max_positions_per_currency=2)
    decision = evaluate_signal(
        signal("EURUSD"), base(open_symbols=("EURUSD", "GBPUSD")), config
    )
    assert decision.approved is False
    assert "CURRENCY_CONCENTRATION" in decision.codes


def test_a_single_open_position_does_not_breach_the_cluster_limit():
    config = make_config(max_positions_per_currency=2)
    decision = evaluate_signal(signal("EURUSD"), base(open_symbols=("EURUSD",)), config)
    assert decision.approved is True, decision.reasons


def test_a_stale_quote_blocks_a_new_trade():
    config = make_config(max_quote_age_minutes=5.0)
    decision = evaluate_signal(signal(), base(quote_age_minutes=5.1), config)
    assert decision.approved is False
    assert "QUOTE_FRESH" in decision.codes


def test_bar_age_limit_scales_with_the_timeframe():
    config = make_config(max_data_age_multiple=3.0)
    assert config.max_bar_age_minutes("M5") == 15
    assert config.max_bar_age_minutes("H1") == 180
    assert config.max_bar_age_minutes("H4") == 720


def test_every_enforced_limit_is_reported_as_a_check():
    decision = evaluate_signal(
        signal(),
        base(
            week_realized_pnl=0.0,
            peak_equity=10_000,
            consecutive_losses=0,
            bar_age_minutes=10,
            quote_age_minutes=1,
        ),
        make_config(),
    )
    for name in (
        "DAILY_LOSS_LIMIT",
        "WEEKLY_LOSS_LIMIT",
        "MAX_DRAWDOWN",
        "CONSECUTIVE_LOSSES",
        "DATA_FRESH",
        "QUOTE_FRESH",
        "MAX_DAILY_TRADES",
        "MAX_OPEN_POSITIONS",
        "MAX_TRADE_RISK",
        "MAX_OPEN_RISK",
        "SPREAD",
        "REWARD_RISK",
    ):
        assert name in decision.checks, name
        assert decision.checks[name] is True, name


def test_paper_tick_refuses_a_stale_real_feed(session, clean_db, first_signal_frame):
    """A real feed whose newest bar is old must not open a simulated position."""

    quality = quality_report(first_signal_frame, "H1")
    quality["last_bar_age_minutes"] = 10_000.0
    bundle = MarketDataBundle(
        frame=first_signal_frame,
        source="ctrader",
        is_synthetic=False,
        quality=quality,
        synced=True,
        provider="ctrader",
    )
    service = PaperTradingService(session, make_config())
    service.market.get_candles = lambda *args, **kwargs: bundle  # type: ignore[assignment]

    result = service.tick("EURUSD", "H1")

    assert result["opened"] is None
    assert result["risk"]["approved"] is False
    assert "DATA_FRESH" in result["risk"]["codes"]
    assert service.positions() == []


def test_a_synthetic_feed_is_exempt_from_freshness_but_labelled(session, clean_db, first_signal_frame):
    quality = quality_report(first_signal_frame, "H1")
    quality["last_bar_age_minutes"] = 10_000.0
    bundle = MarketDataBundle(
        frame=first_signal_frame,
        source="synthetic",
        is_synthetic=True,
        quality=quality,
        synced=False,
        provider="synthetic",
    )
    service = PaperTradingService(session, make_config())
    service.market.get_candles = lambda *args, **kwargs: bundle  # type: ignore[assignment]

    result = service.tick("EURUSD", "H1")

    assert result["opened"] is not None
    assert result["data"]["is_synthetic"] is True
