from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.config import Settings
from app.market_data.quality import quality_report
from app.market_data.service import MarketDataBundle
from app.paper.service import PAPER, PaperTradingService
from app.strategies import EmaTrendStrategy


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_currency="USD",
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        max_daily_trades=10,
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=0.0,
    )
    values.update(overrides)
    return Settings(**values)


def make_service(session, frame):
    service = PaperTradingService(session, make_config())
    bundle = MarketDataBundle(
        frame=frame,
        source="synthetic",
        is_synthetic=True,
        quality=quality_report(frame, "H1"),
        synced=False,
        provider="synthetic",
    )
    service.market.get_candles = lambda *args, **kwargs: bundle  # type: ignore[assignment]
    return service


def test_account_is_created_with_paper_label(session, clean_db):
    service = PaperTradingService(session, make_config())
    account = service.get_account()
    assert account.label == PAPER
    assert account.balance == 10_000
    summary = service.account_summary(account)
    assert summary["simulated"] is True
    assert "no broker" in summary["note"].lower()


def test_tick_opens_labelled_paper_position(session, clean_db, first_signal_frame):
    service = make_service(session, first_signal_frame)
    result = service.tick("EURUSD", "H1")

    assert result["label"] == PAPER
    assert result["opened"] is not None
    assert result["opened"]["label"] == PAPER
    assert result["risk"]["approved"] is True
    assert result["execution"].startswith("NONE")

    positions = service.positions()
    assert len(positions) == 1
    assert positions[0]["symbol"] == "EURUSD"
    assert positions[0]["direction"] in {"BUY", "SELL"}

    # Re-running the same bar must not duplicate the position.
    again = service.tick("EURUSD", "H1")
    assert again["opened"] is None
    assert len(service.positions()) == 1


def test_closing_a_position_records_a_paper_trade_and_updates_balance(
    session, clean_db, first_signal_frame
):
    service = make_service(session, first_signal_frame)
    service.tick("EURUSD", "H1")
    account = service.get_account()
    position = service.open_positions(account)[0]

    exit_price = (
        position.entry_price + 0.0020
        if position.direction == "BUY"
        else position.entry_price - 0.0020
    )
    trade = service._close_position(
        account, position, exit_price, "TAKE_PROFIT", datetime.now(timezone.utc)
    )
    session.commit()

    assert trade.label == PAPER
    assert trade.pnl > 0
    assert "Simulated" in trade.note
    assert service.open_positions(account) == []
    assert service.get_account().balance > 10_000


def test_reset_clears_simulated_history(session, clean_db, first_signal_frame):
    service = make_service(session, first_signal_frame)
    service.tick("EURUSD", "H1")
    account = service.get_account()
    position = service.open_positions(account)[0]
    service._close_position(
        account, position, position.entry_price, "END_OF_DATA", datetime.now(timezone.utc)
    )
    session.commit()
    assert service.trades()

    summary = service.reset()
    assert summary["balance"] == summary["starting_balance"]
    assert service.trades() == []
    assert service.positions() == []


def test_tick_requires_market_data(session, clean_db):
    service = PaperTradingService(session, make_config())
    service.market.get_candles = lambda *args, **kwargs: (_ for _ in ()).throw(  # type: ignore[assignment]
        RuntimeError("no data")
    )
    with pytest.raises(RuntimeError):
        service.tick("EURUSD", "H1")


# --- audit regressions: single account, risk budget ----------------------
def test_paper_account_selection_is_deterministic_with_duplicate_rows(session, clean_db):
    from app.db.models import PaperAccount

    for balance in (4_000.0, 5_000.0, 6_000.0):
        session.add(
            PaperAccount(
                currency="USD",
                starting_balance=balance,
                balance=balance,
                label=PAPER,
            )
        )
    session.commit()

    service = PaperTradingService(session, make_config())
    first = service.get_account()
    second = PaperTradingService(session, make_config()).get_account()

    assert first.id == min(row.id for row in session.query(PaperAccount).all())
    assert second.id == first.id
    assert first.balance == 4_000.0
    # Empty duplicates are intentionally consolidated, not merely ignored.
    assert session.query(PaperAccount).count() == 1


def test_paper_tick_keeps_planned_risk_inside_the_budget(session, clean_db, first_signal_frame):
    config = make_config(
        account_balance=5_000,
        risk_per_trade_pct=0.25,
        backtest_spread_pips=1.0,
        backtest_commission_per_lot=3.5,
    )
    service = PaperTradingService(session, config)
    bundle = MarketDataBundle(
        frame=first_signal_frame,
        source="synthetic",
        is_synthetic=True,
        quality=quality_report(first_signal_frame, "H1"),
        synced=False,
        provider="synthetic",
    )
    service.market.get_candles = lambda *args, **kwargs: bundle  # type: ignore[assignment]

    result = service.tick("EURUSD", "H1")
    budget = 5_000 * 0.25 / 100.0

    assert result["risk"]["status"] in {"APPROVED", "BLOCKED"}
    sizing = result["risk"]["sizing"]
    if sizing is not None:
        assert sizing["planned_loss"] <= budget + 1e-9
        assert sizing["max_loss_ratio"] <= 1.0 + 1e-9
    if result["opened"] is not None:
        position_risk = result["opened"]["risk_amount"]
        assert position_risk <= budget + 1e-9


def test_a_tick_answers_with_everything_the_terminal_shows(
    session, clean_db, first_signal_frame
):
    """The Trade Terminal renders the feed, the gate's reasons and the closures.

    It used to keep only enough for a toast, so a tick that refused on a stale bar was
    reported as "no setup on the latest closed bar" — the strategy blamed for a data
    problem. These are the fields that answer the question, so they are asserted.
    """

    service = make_service(session, first_signal_frame)
    result = service.tick("EURUSD", "H1")

    # Feed provenance and freshness, with the fields the page reads by name.
    data = result["data"]
    assert {"source", "is_synthetic", "stale", "data_age_minutes", "symbol", "timeframe"} <= set(data)
    assert data["symbol"] == "EURUSD" and data["timeframe"] == "H1"

    # The gate's verdict carries a code and human reasons.
    assert result["risk"]["approved"] is True
    assert "display_code" in result["risk"]
    assert isinstance(result["risk"]["reasons"], list)

    # Closures are reported explicitly, because a tick can act without opening anything.
    assert result["closed"] == [] or isinstance(result["closed"], list)


def test_duplicate_empty_sandbox_accounts_are_consolidated(session, clean_db):
    from app.db.models import PaperAccount

    for _ in range(3):
        session.add(
            PaperAccount(
                currency="USD",
                starting_balance=5_000,
                balance=5_000,
                label=PAPER,
            )
        )
    session.commit()

    service = PaperTradingService(session, make_config())
    account = service.get_account()
    session.commit()

    remaining = list(session.query(PaperAccount).order_by(PaperAccount.id))
    assert [row.id for row in remaining] == [account.id]
    assert account.label == PAPER
