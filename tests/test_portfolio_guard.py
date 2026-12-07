"""M3 / P1-3 — portfolio-wide exposure is measured, capped, and only ever reduced.

The gap: `compute_exposure()` is called with **one** adapter's positions
(`account_engine.py:294`), so two accounts could each hold a compliant 1% of risk on
correlated EURUSD and GBPUSD while the platform carried 2%+ on the same dollar move.

These tests pin the four properties that make the guard worth having:

1. it **sees** the aggregate, across accounts and environments;
2. it can only **reduce** a budget, never raise one;
3. **unmeasured is not zero** — an unpriced position or a foreign-currency book is a
   refusal reason, not a silent pass;
4. a **risk-budget** breach is refused, not "reduced" into a smaller lie.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.config import Settings
from app.risk.portfolio import (
    PORTFOLIO_OPEN_RISK,
    PORTFOLIO_SYMBOL_CONCENTRATION,
    PORTFOLIO_UNMEASURED,
    AccountBook,
    PortfolioGuard,
    compute_portfolio,
    project_portfolio_order,
)


@dataclass
class Pos:
    symbol: str
    side: str
    volume: float
    entry_price: float
    stop_price: float | None = None


def config(**overrides) -> Settings:
    """A deployment with the caps this test needs, stated explicitly."""

    values = dict(
        _env_file=None,
        account_currency="USD",
        account_balance=10_000.0,
        max_gross_exposure_pct=500.0,
        max_symbol_exposure_pct=200.0,
        max_currency_exposure_pct=300.0,
        max_open_risk_pct=1.0,
    )
    values.update(overrides)
    return Settings(**values)


def book(
    account_id="acc-a",
    *,
    environment="demo",
    equity=10_000.0,
    currency="USD",
    positions=(),
):
    return AccountBook(
        account_id=account_id,
        broker="mt5",
        environment=environment,
        equity=equity,
        currency=currency,
        positions=tuple(positions),
    )


def order(report, *, volume, symbol="EURUSD", price=1.0850, planned_loss=0.0, cfg=None):
    return project_portfolio_order(
        report,
        symbol=symbol,
        side="buy",
        volume=volume,
        price=price,
        account_id="acc-a",
        environment="demo",
        planned_loss=planned_loss,
        config=cfg or config(),
    )


# --- 1: it sees the aggregate ----------------------------------------------
def test_two_accounts_on_correlated_pairs_are_visible_together():
    """The P1-3 case: EUR and GBP both short the dollar, in two different books."""

    books = [
        book("acc-a", positions=[Pos("EURUSD", "buy", 0.5, 1.0850, 1.0800)]),
        book(
            "acc-b",
            environment="live",
            positions=[Pos("GBPUSD", "buy", 0.5, 1.2700, 1.2650)],
        ),
    ]

    report = compute_portfolio(books, config=config())

    assert report.total_equity == 20_000.0
    assert report.books == ["acc-a", "acc-b"]
    # EUR 0.5 lot and GBP 0.5 lot are two symbols *and* one dollar position.
    assert report.by_currency["USD"] == pytest.approx(report.gross_notional)
    assert report.by_currency["EUR"] > 0 and report.by_currency["GBP"] > 0
    assert report.by_environment["demo"] > 0
    assert report.by_environment["live"] > 0
    assert report.unmeasured == []
    assert report.open_risk_amount > 0


def test_the_aggregate_is_what_the_cap_uses_not_the_single_book():
    books = [
        book("acc-a", positions=[Pos("EURUSD", "buy", 0.4, 1.0850, 1.0800)]),
        book("acc-b", positions=[Pos("EURUSD", "buy", 0.4, 1.0850, 1.0800)]),
    ]
    report = compute_portfolio(books, config=config())

    assert report.by_symbol["EURUSD"] == pytest.approx(
        2 * 0.4 * 100_000 * 1.0850, rel=1e-6
    )

    verdict = order(report, volume=10.0)

    assert verdict.ok is False
    assert PORTFOLIO_SYMBOL_CONCENTRATION in verdict.codes


# --- 2: passes unchanged, or reduces ---------------------------------------
def test_an_order_inside_every_cap_passes_unchanged():
    report = compute_portfolio(
        [book("acc-a", positions=[Pos("EURUSD", "buy", 0.1, 1.0850, 1.0800)])],
        config=config(),
    )

    # The open 0.1 lot already uses 10,850 of the 20,000 symbol cap (200% of 10k), so
    # 0.08 lots (8,680) is the largest size that still fits.
    verdict = order(report, volume=0.08)

    assert verdict.ok is True
    assert verdict.volume == 0.08
    assert verdict.reduced is False
    assert verdict.reduced is False
    assert verdict.codes == ()


def test_an_order_over_the_cap_is_reduced_not_refused():
    """Reduction is the guard's one permitted action inside the budget."""

    cfg = config()
    report = compute_portfolio(
        [book("acc-a", positions=[Pos("EURUSD", "buy", 0.1, 1.0850, 1.0800)])],
        config=cfg,
    )

    verdict = order(report, volume=4.0, cfg=cfg)

    assert verdict.ok is True
    assert verdict.reduced is True
    assert verdict.volume is not None
    assert verdict.volume < 4.0
    assert verdict.volume >= 0.01
    assert PORTFOLIO_SYMBOL_CONCENTRATION in verdict.codes
    # The reduced size really does fit the binding cap.
    projected = report.by_symbol["EURUSD"] + verdict.volume * 100_000 * 1.0850
    assert projected <= report.total_equity * cfg.max_symbol_exposure_pct / 100.0 + 1e-6


def test_the_guard_never_returns_more_than_it_was_asked_for():
    report = compute_portfolio([book("acc-a")], config=config())

    verdict = order(report, volume=0.37)

    assert verdict.volume is not None and verdict.volume <= 0.37


# --- 3: unmeasured is not zero ---------------------------------------------
def test_an_unpriceable_symbol_is_a_refusal_not_a_zero():
    report = compute_portfolio([book("acc-a")], config=config())

    verdict = order(report, symbol="NOTAPAIR", volume=0.1, price=1.0)

    assert verdict.ok is False
    assert verdict.codes == (PORTFOLIO_UNMEASURED,)


def test_a_book_in_another_currency_makes_the_aggregate_unmeasurable():
    books = [book("acc-a"), book("acc-kes", equity=100_000.0, currency="KES")]

    report = compute_portfolio(books, config=config())
    assert report.excluded_books == ["acc-kes"]

    verdict = order(report, volume=0.1)

    assert verdict.ok is False
    assert verdict.codes == (PORTFOLIO_UNMEASURED,)


def test_a_position_without_a_stop_is_named_rather_than_counted_as_zero_risk():
    report = compute_portfolio(
        [book("acc-a", positions=[Pos("EURUSD", "buy", 0.5, 1.0850, None)])],
        config=config(),
    )

    assert report.open_risk_amount == 0.0
    assert any("no stop" in row for row in report.unmeasured)


def test_an_unknown_portfolio_equity_cannot_cap_anything():
    report = compute_portfolio([book("acc-a", equity=0.0)], config=config())

    verdict = order(report, volume=0.1)

    assert verdict.ok is False
    assert "cannot be capped" in " ".join(verdict.reasons)


# --- 4: a risk-budget breach is a refusal ----------------------------------
def test_an_open_risk_breach_is_refused_not_disguised_as_a_smaller_order():
    """Shrinking lots to "fit" a risk cap is sizing's job, not the guard's."""

    cfg = config(max_open_risk_pct=1.0)  # cap = 100.0
    report = compute_portfolio(
        [book("acc-a", positions=[Pos("EURUSD", "buy", 0.5, 1.0850, 1.0800)])],
        config=cfg,
    )
    assert report.open_risk_amount > 100.0, "the fixture must already breach the cap"

    verdict = order(report, volume=0.1, planned_loss=60.0, cfg=cfg)

    assert verdict.ok is False
    assert PORTFOLIO_OPEN_RISK in verdict.codes
    assert verdict.volume is None


# --- the object the executor holds -----------------------------------------
def test_the_guard_reads_the_books_at_the_moment_of_the_order():
    """A snapshot at construction would authorise today's order with yesterday's book."""

    state = {"books": [book("acc-a")]}
    guard = PortfolioGuard(lambda: state["books"], config=config())

    def evaluate():
        return guard.evaluate(
            symbol="EURUSD",
            side="buy",
            volume=0.15,
            price=1.0850,
            account_id="acc-a",
            environment="demo",
        )

    first = evaluate()
    assert first.ok is True and first.volume == 0.15

    # The other account now holds a large EURUSD position.
    state["books"] = [
        book("acc-a"),
        book("acc-b", positions=[Pos("EURUSD", "buy", 0.5, 1.0850, 1.0800)]),
    ]
    second = evaluate()

    # acc-b's 0.5 lot already exceeds the 40,000 symbol cap, so the *same* order that
    # was fine a moment ago is now refused: the guard read the book again.
    assert second.ok is False
    assert second.volume is None

