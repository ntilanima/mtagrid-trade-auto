"""Portfolio-wide exposure governance (M3 / P1-3).

The gap this closes
-------------------
``app/risk/exposure.py`` answers "how much notional does **this account** carry?"
and enforces caps on it. It is called with one adapter's positions
(`account_engine.py:294`), so the platform never sees the sum. Two engines on two
accounts can each hold 1% of risk on correlated EURUSD and GBPUSD — the per-account
gates are both satisfied, and the deployment is carrying 2%+ on the same dollar move.

This module is the aggregate layer. It is **deterministic**: no AI, no broker call, no
network. It reads books the caller supplies, reuses the per-account notional maths
rather than re-deriving it, and returns a decision with a stable code.

Two rules, both inherited from the layer it extends:

1. **Unmeasured is not zero.** A position whose notional cannot be priced, or a book
   whose currency cannot be expressed in the reporting currency, makes the *candidate
   order* refusable (`PORTFOLIO_UNMEASURED`) rather than invisible.
2. **It may reduce a budget, never raise one.** The guard can return a smaller volume
   that fits inside every portfolio cap; it can never return a larger one, and it can
   never approve a volume the per-account gate refused.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.broker.models import InstrumentSpec
from app.config import Settings, settings
from app.risk.exposure import ExposureReport, _currency_codes, compute_exposure

__all__ = [
    "AccountBook",
    "PortfolioGuard",
    "PortfolioReport",
    "PortfolioVerdict",
    "compute_portfolio",
    "project_portfolio_order",
]

EXPOSURE_UNKNOWN = "EXPOSURE_UNKNOWN"

Resolver = Callable[[str], InstrumentSpec | None]

#: Refusal codes. Stable, because an operator and a test both read them.
PORTFOLIO_GROSS_EXPOSURE = "PORTFOLIO_GROSS_EXPOSURE"
PORTFOLIO_SYMBOL_CONCENTRATION = "PORTFOLIO_SYMBOL_CONCENTRATION"
PORTFOLIO_CURRENCY_CONCENTRATION = "PORTFOLIO_CURRENCY_CONCENTRATION"
PORTFOLIO_OPEN_RISK = "PORTFOLIO_OPEN_RISK"
PORTFOLIO_UNMEASURED = "PORTFOLIO_UNMEASURED"
PORTFOLIO_EMPTY = "PORTFOLIO_EMPTY"


@dataclass(frozen=True)
class AccountBook:
    """One account's contribution to the portfolio.

    ``positions`` is whatever :func:`app.risk.exposure.compute_exposure` can read
    (broker positions, ledger rows, mappings). ``equity`` is that account's own
    equity in ``currency``; the guard never guesses it from a deployment setting.
    """

    account_id: str
    broker: str
    environment: str
    equity: float
    currency: str
    positions: Sequence[Any] = ()
    resolver: Resolver | None = None
    #: Open risk already committed on this account, in its own currency. Optional:
    #: when absent the guard derives it from the positions that carry a stop.
    open_risk_amount: float | None = None


@dataclass
class PortfolioReport:
    currency: str
    total_equity: float = 0.0
    gross_notional: float = 0.0
    net_notional: float = 0.0
    by_symbol: dict[str, float] = field(default_factory=dict)
    by_currency: dict[str, float] = field(default_factory=dict)
    by_account: dict[str, float] = field(default_factory=dict)
    by_environment: dict[str, float] = field(default_factory=dict)
    open_risk_amount: float = 0.0
    #: Positions that could not be measured, as ``account:symbol``.
    unmeasured: list[str] = field(default_factory=list)
    #: Books excluded because their currency differs from the reporting currency.
    excluded_books: list[str] = field(default_factory=list)
    books: list[str] = field(default_factory=list)
    per_account: dict[str, ExposureReport] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "currency": self.currency,
            "books": sorted(self.books),
            "total_equity": round(self.total_equity, 2),
            "gross_notional": round(self.gross_notional, 2),
            "net_notional": round(self.net_notional, 2),
            "gross_leverage": (
                round(self.gross_notional / self.total_equity, 3)
                if self.total_equity
                else None
            ),
            "by_symbol": {k: round(v, 2) for k, v in sorted(self.by_symbol.items())},
            "by_currency": {k: round(v, 2) for k, v in sorted(self.by_currency.items())},
            "by_account": {k: round(v, 2) for k, v in sorted(self.by_account.items())},
            "by_environment": {
                k: round(v, 2) for k, v in sorted(self.by_environment.items())
            },
            "open_risk_amount": round(self.open_risk_amount, 2),
            "unmeasured": sorted(self.unmeasured),
            "excluded_books": sorted(self.excluded_books),
        }


@dataclass(frozen=True)
class PortfolioVerdict:
    ok: bool
    codes: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    checks: dict = field(default_factory=dict)
    #: The volume that fits inside every cap. Never larger than the requested one.
    volume: float | None = None
    reduced: bool = False

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "codes": list(self.codes),
            "reasons": list(self.reasons),
            "checks": dict(self.checks),
            "volume": None if self.volume is None else round(float(self.volume), 4),
            "reduced": self.reduced,
        }


def spec_from_table(symbol: str) -> InstrumentSpec | None:
    """An :class:`InstrumentSpec` built from the shared instrument table.

    No broker is contacted: this is the deployment's own description of the symbol
    (pip size, contract size, digits), which is exactly what notional maths needs.
    Volume limits are deliberately permissive here — this resolver is used for
    *measuring*, never for sizing an order; sizing always asks the adapter.
    """

    from app.market_data.instruments import INSTRUMENTS, normalise_symbol

    try:
        instrument = INSTRUMENTS.get(normalise_symbol(symbol))
    except Exception:  # noqa: BLE001 - an unknown symbol is "unmeasured", not a crash
        return None
    if instrument is None:
        return None
    return InstrumentSpec(
        broker="portfolio",
        symbol=instrument.symbol,
        broker_symbol=instrument.symbol,
        digits=instrument.digits,
        pip_size=instrument.pip_size,
        contract_size=instrument.contract_size,
        volume_min=0.01,
        volume_max=1000.0,
        volume_step=0.01,
    )


def _resolver_for(book: AccountBook) -> Resolver:
    return book.resolver if book.resolver is not None else spec_from_table



def _risk_of(
    book: AccountBook, resolver: Resolver, config: Settings
) -> tuple[float, list[str]]:
    """Open risk in the book's own currency, from positions that carry a stop.

    A position without a stop contributes **nothing** to this figure and is reported
    by name: an unprotected position's risk is unbounded, and pretending it is zero is
    how a "risk" number ends up reassuring.
    """

    from app.risk.sizing import pip_value_per_lot

    total = 0.0
    unprotected: list[str] = []
    for position in book.positions or ():
        symbol = str(getattr(position, "symbol", "") or "").upper()
        stop = getattr(position, "stop_price", None) or getattr(position, "stop", None)
        entry = (
            getattr(position, "entry_price", None)
            or getattr(position, "price_open", None)
            or getattr(position, "price", None)
        )
        try:
            volume = float(getattr(position, "volume", 0.0) or 0.0)
        except (TypeError, ValueError):
            volume = 0.0
        if stop is None or entry is None or volume <= 0:
            if symbol:
                unprotected.append(symbol)
            continue
        spec = resolver(symbol)
        if spec is None or spec.pip_size <= 0:
            if symbol:
                unprotected.append(symbol)
            continue
        try:
            risk_pips = abs(float(entry) - float(stop)) / spec.pip_size
            total += risk_pips * pip_value_per_lot(symbol, config) * volume
        except Exception:  # noqa: BLE001 - unmeasurable risk is reported, not summed
            if symbol:
                unprotected.append(symbol)
    return total, unprotected


def compute_portfolio(
    books: Iterable[AccountBook],
    *,
    currency: str | None = None,
    config: Settings | None = None,
) -> PortfolioReport:
    """Aggregate every book into one report, in a single reporting currency.

    A book quoted in another currency is **excluded and named**, not converted with an
    invented rate: summing them needs a real cross rate, and a made-up one is worse
    than a visible gap.
    """

    cfg = config or settings
    target = (currency or cfg.account_currency or "USD").upper()
    report = PortfolioReport(currency=target)

    for book in books or ():
        book_currency = (book.currency or "").upper()
        if book_currency and book_currency != target:
            report.excluded_books.append(book.account_id)
            continue
        resolver = _resolver_for(book)
        exposure = compute_exposure(
            list(book.positions or ()),
            resolver=resolver,
            equity=float(book.equity or 0.0),
            currency=target,
            config=cfg,
        )
        report.per_account[book.account_id] = exposure
        report.books.append(book.account_id)
        report.total_equity += max(0.0, float(book.equity or 0.0))
        report.gross_notional += exposure.gross_notional
        report.net_notional += exposure.net_notional
        for symbol, value in exposure.by_symbol.items():
            report.by_symbol[symbol] = report.by_symbol.get(symbol, 0.0) + value
        for code, value in exposure.by_currency.items():
            report.by_currency[code] = report.by_currency.get(code, 0.0) + value
        report.by_account[book.account_id] = exposure.gross_notional
        environment = (book.environment or "unknown").lower()
        report.by_environment[environment] = (
            report.by_environment.get(environment, 0.0) + exposure.gross_notional
        )
        report.unmeasured.extend(
            f"{book.account_id}:{symbol}" for symbol in exposure.unknown
        )
        if book.open_risk_amount is not None:
            report.open_risk_amount += max(0.0, float(book.open_risk_amount))
        else:
            risk, unprotected = _risk_of(book, resolver, cfg)
            report.open_risk_amount += risk
            report.unmeasured.extend(
                f"{book.account_id}:{symbol} (no stop)" for symbol in unprotected
            )

    return report



def project_portfolio_order(
    report: PortfolioReport,
    *,
    symbol: str,
    side: str,
    volume: float,
    price: float,
    account_id: str,
    environment: str,
    planned_loss: float = 0.0,
    spec: InstrumentSpec | None = None,
    config: Settings | None = None,
) -> PortfolioVerdict:
    """Would one more order breach a **portfolio** cap?

    Returns the largest volume that fits (``volume``), or a refusal with codes. The
    returned volume is ``min(requested, room)`` — never larger than what was asked for,
    which is what makes "may reduce, never increase" true by construction.
    """

    cfg = config or settings
    symbol = (symbol or "").upper()
    base, quote = _currency_codes(symbol)
    instrument = spec or spec_from_table(symbol)

    if instrument is None or not base or price <= 0 or volume <= 0:
        return PortfolioVerdict(
            ok=False,
            codes=(PORTFOLIO_UNMEASURED,),
            reasons=(
                f"{symbol or 'the instrument'} cannot be priced portfolio-wide "
                "(unknown instrument, price or volume); the order is refused",
            ),
        )
    if report.excluded_books:
        return PortfolioVerdict(
            ok=False,
            codes=(PORTFOLIO_UNMEASURED,),
            reasons=(
                "the portfolio holds book(s) in another currency ("
                + ", ".join(sorted(report.excluded_books))
                + "), so a portfolio-wide cap cannot be measured",
            ),
        )

    from app.risk.account_sizing import conversion_rate

    try:
        rate = conversion_rate(quote, report.currency, cfg)
    except ValueError as exc:
        return PortfolioVerdict(
            ok=False,
            codes=(PORTFOLIO_UNMEASURED,),
            reasons=(f"{symbol} cannot be converted into {report.currency}: {exc}",),
        )

    per_unit = float(instrument.contract_size) * float(price) * float(rate)
    if per_unit <= 0:
        return PortfolioVerdict(
            ok=False,
            codes=(PORTFOLIO_UNMEASURED,),
            reasons=(f"{symbol} prices to zero notional; the order is refused",),
        )

    equity = report.total_equity
    limits: dict[str, tuple[float, float, str]] = {
        PORTFOLIO_GROSS_EXPOSURE: (
            cfg.max_gross_exposure_pct,
            report.gross_notional,
            "total portfolio notional",
        ),
        PORTFOLIO_SYMBOL_CONCENTRATION: (
            cfg.max_symbol_exposure_pct,
            report.by_symbol.get(symbol, 0.0),
            f"portfolio notional on {symbol}",
        ),
    }
    for code in (base, quote):
        limits[f"{PORTFOLIO_CURRENCY_CONCENTRATION}_{code}"] = (
            cfg.max_currency_exposure_pct,
            report.by_currency.get(code, 0.0),
            f"portfolio notional in {code}",
        )

    checks: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    room_volume = float(volume)
    #: A cap that cannot be measured cannot be satisfied by shrinking the order: the
    #: guard refuses rather than reducing into an unknown budget.
    uncappable = False

    for code, (pct, used, label) in limits.items():
        cap = equity * float(pct) / 100.0 if equity else 0.0
        if cap <= 0:
            checks[code] = {"label": label, "ok": False, "cap": 0.0, "used": round(used, 2)}
            failures.append(f"{label} cannot be capped (portfolio equity is unknown)")
            uncappable = True
            continue

        room = max(0.0, cap - used)
        fits = room / per_unit
        checks[code] = {
            "label": label,
            "used": round(used, 2),
            "cap": round(cap, 2),
            "room": round(room, 2),
            "would_be": round(used + float(volume) * per_unit, 2),
            "ok": float(volume) <= fits + 1e-9,
        }
        room_volume = min(room_volume, fits)

    open_risk_breached = False
    if planned_loss:
        cap = equity * float(cfg.max_open_risk_pct) / 100.0 if equity else 0.0
        projected = report.open_risk_amount + float(planned_loss)
        open_risk_breached = projected > cap + 1e-9
        checks[PORTFOLIO_OPEN_RISK] = {
            "label": "portfolio open risk",
            "used": round(report.open_risk_amount, 2),
            "cap": round(cap, 2),
            "would_be": round(projected, 2),
            "ok": not open_risk_breached,
        }
        if open_risk_breached:
            failures.append(
                f"open risk would reach {projected:.2f} against a {cap:.2f} portfolio cap"
            )


    for code, row in checks.items():
        if not row["ok"] and code != PORTFOLIO_OPEN_RISK:
            failures.append(
                f"{row['label']} would exceed its cap "
                f"({row.get('would_be')} vs {row.get('cap')})"
            )

    step = float(instrument.volume_step) or 0.01
    reduced_volume = 0.0
    if room_volume > 0:
        reduced_volume = round(int(room_volume / step + 1e-9) * step, 8)
    reduced_volume = min(reduced_volume, float(volume))

    if not failures:
        return PortfolioVerdict(
            ok=True,
            codes=(),
            reasons=("within every portfolio cap",),
            checks=checks,
            volume=float(volume),
            reduced=False,
        )

    # A pure *volume* breach can be reduced inside the budget. An open-risk breach
    # cannot: shrinking lots to "fit" a risk cap is the sizing layer's job, and this
    # guard must not disguise a risk-budget breach as a rounding problem. Neither can
    # an uncappable cap, because there is no budget to fit inside.
    if (
        not open_risk_breached
        and not uncappable
        and reduced_volume >= float(instrument.volume_min)
    ):

        return PortfolioVerdict(
            ok=True,
            codes=tuple(sorted({c for c, row in checks.items() if not row["ok"]})),
            reasons=(
                f"reduced to {reduced_volume:g} lots to stay inside the portfolio caps",
            ),
            checks=checks,
            volume=reduced_volume,
            reduced=reduced_volume < float(volume),
        )

    return PortfolioVerdict(
        ok=False,
        codes=tuple(sorted({c for c, row in checks.items() if not row["ok"]})),
        reasons=tuple(failures),
        checks=checks,
        volume=None,
        reduced=False,
    )


class PortfolioGuard:
    """The object an executor consults before submitting.

    ``books`` is a callable so the guard reads the portfolio at the moment of the
    order: a snapshot taken at boot would authorise today's exposure with yesterday's
    positions.
    """

    def __init__(
        self,
        books: Callable[[], Iterable[AccountBook]],
        *,
        config: Settings | None = None,
    ) -> None:
        self._books = books
        self.config = config or settings

    def report(self) -> PortfolioReport:
        return compute_portfolio(self._books(), config=self.config)

    def evaluate(
        self,
        *,
        symbol: str,
        side: str,
        volume: float,
        price: float,
        account_id: str,
        environment: str,
        planned_loss: float = 0.0,
        spec: InstrumentSpec | None = None,
    ) -> PortfolioVerdict:
        report = self.report()
        return project_portfolio_order(
            report,
            symbol=symbol,
            side=side,
            volume=volume,
            price=price,
            account_id=account_id,
            environment=environment,
            planned_loss=planned_loss,
            spec=spec,
            config=self.config,
        )

