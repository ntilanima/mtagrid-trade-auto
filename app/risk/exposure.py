"""Per-account exposure in money, not in position counts.

The risk gate already caps the number of positions and how many share a currency.
M5 adds the missing question: **how much notional is actually open**, by symbol
and by currency leg, and what would a candidate order add to it.

Three rules keep this honest:

1. notional is converted into the account's currency with the configured rates;
   an instrument whose quote currency cannot be converted is *unmeasured*, not
   assumed to be zero;
2. a cap that cannot be measured is treated as breached (the candidate order is
   refused with ``EXPOSURE_UNKNOWN``), because shipping an order you cannot price
   is not a smaller risk, it is an unknown one;
3. long and short notionals are both reported: gross (sum of magnitudes) is what
   the leverage cap uses, net (signed) is what a human wants to read.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.broker.models import InstrumentSpec
from app.config import Settings, settings
from app.risk.account_sizing import conversion_rate

__all__ = [
    "EXPOSURE_UNKNOWN",
    "ExposureReport",
    "compute_exposure",
    "project_order",
]

EXPOSURE_UNKNOWN = "EXPOSURE_UNKNOWN"

Resolver = Callable[[str], InstrumentSpec | None]


def _field(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _side(item: Any) -> str:
    raw = _field(item, "side", "")
    text = getattr(raw, "value", raw)
    return str(text or "").lower()


def _price(item: Any) -> float:
    for key in ("entry_price", "price", "open_price", "price_open"):
        value = _field(item, key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
    return 0.0


@dataclass(frozen=True)
class ExposureLine:
    symbol: str
    side: str
    volume: float
    notional: float
    currency: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "volume": round(self.volume, 4),
            "notional": round(self.notional, 2),
            "currency": self.currency,
        }


@dataclass
class ExposureReport:
    currency: str
    equity: float
    gross_notional: float = 0.0
    net_notional: float = 0.0
    by_symbol: dict[str, float] = field(default_factory=dict)
    by_currency: dict[str, float] = field(default_factory=dict)
    lines: list[ExposureLine] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "currency": self.currency,
            "equity": round(self.equity, 2),
            "gross_notional": round(self.gross_notional, 2),
            "net_notional": round(self.net_notional, 2),
            "gross_leverage": (
                round(self.gross_notional / self.equity, 3) if self.equity else None
            ),
            "net_leverage": (
                round(self.net_notional / self.equity, 3) if self.equity else None
            ),
            "by_symbol": {key: round(value, 2) for key, value in sorted(self.by_symbol.items())},
            "by_currency": {
                key: round(value, 2) for key, value in sorted(self.by_currency.items())
            },
            "positions": [line.to_dict() for line in self.lines],
            "unknown": sorted(self.unknown),
        }

    # --- caps ---------------------------------------------------------
    def limits(self, config: Settings | None = None) -> dict[str, dict[str, Any]]:
        cfg = config or settings

        def row(used: float, pct: float) -> dict[str, Any]:
            limit = self.equity * float(pct) / 100.0
            return {
                "used": round(used, 2),
                "limit": round(limit, 2),
                "remaining": round(max(0.0, limit - used), 2),
                "used_pct": round((used / limit * 100.0) if limit else 0.0, 2),
                "ok": used <= limit + 1e-9,
            }

        return {
            "gross": row(self.gross_notional, cfg.max_gross_exposure_pct),
            "by_symbol": {
                symbol: row(value, cfg.max_symbol_exposure_pct)
                for symbol, value in sorted(self.by_symbol.items())
            },
            "by_currency": {
                currency: row(value, cfg.max_currency_exposure_pct)
                for currency, value in sorted(self.by_currency.items())
            },
        }


def _currency_codes(symbol: str) -> tuple[str, str]:
    text = (symbol or "").upper()
    if len(text) >= 6:
        return text[:3], text[3:6]
    return "", ""


def compute_exposure(
    positions: list[Any],
    *,
    resolver: Resolver,
    equity: float,
    currency: str,
    config: Settings | None = None,
) -> ExposureReport:
    """Build the account's exposure report from its own open positions."""

    cfg = config or settings
    report = ExposureReport(currency=(currency or "").upper(), equity=max(0.0, float(equity)))
    account_currency = report.currency
    for position in positions or []:
        symbol = str(_field(position, "symbol", "") or "").upper()
        try:
            volume = float(_field(position, "volume", 0.0) or 0.0)
        except (TypeError, ValueError):
            volume = 0.0
        side = _side(position)
        price = _price(position)
        spec = resolver(symbol) if symbol else None
        if volume <= 0 or price <= 0 or spec is None:
            report.unknown.append(symbol or "?")
            continue
        base, quote = _currency_codes(symbol)
        if not base or not quote:
            report.unknown.append(symbol)
            continue
        try:
            rate = conversion_rate(quote, account_currency, cfg)
        except ValueError:
            report.unknown.append(symbol)
            continue
        notional = volume * float(spec.contract_size) * price * rate
        signed = notional if side in ("buy", "long") else -notional
        report.lines.append(
            ExposureLine(
                symbol=symbol,
                side=side or "unknown",
                volume=volume,
                notional=notional,
                currency=account_currency,
            )
        )
        report.gross_notional += abs(notional)
        report.net_notional += signed
        report.by_symbol[symbol] = report.by_symbol.get(symbol, 0.0) + abs(notional)
        # Both legs of the pair are exposure: EURUSD consumes EUR *and* USD.
        for code in (base, quote):
            report.by_currency[code] = report.by_currency.get(code, 0.0) + abs(notional)
    return report


def project_order(
    report: ExposureReport,
    *,
    symbol: str,
    volume: float,
    price: float,
    spec: InstrumentSpec | None,
    config: Settings | None = None,
) -> dict[str, Any]:
    """Would one more order breach a cap?  Returns the decision and the numbers."""

    cfg = config or settings
    symbol = (symbol or "").upper()
    base, quote = _currency_codes(symbol)
    if spec is None or not base or volume <= 0 or price <= 0:
        return {
            "ok": False,
            "code": EXPOSURE_UNKNOWN,
            "message": (
                f"{symbol or 'the instrument'} cannot be priced, so its exposure "
                "cannot be measured; the order is refused"
            ),
            "notional": None,
            "checks": {},
        }
    try:
        rate = conversion_rate(quote, report.currency, cfg)
    except ValueError as exc:
        return {
            "ok": False,
            "code": EXPOSURE_UNKNOWN,
            "message": f"{symbol} cannot be converted into {report.currency}: {exc}",
            "notional": None,
            "checks": {},
        }

    notional = abs(volume * float(spec.contract_size) * float(price) * rate)
    equity = report.equity
    checks: dict[str, dict[str, Any]] = {}

    def check(code: str, used: float, pct: float, label: str) -> bool:
        limit = equity * float(pct) / 100.0
        ok = used <= limit + 1e-9
        checks[code] = {
            "label": label,
            "used": round(used, 2),
            "limit": round(limit, 2),
            "ok": ok,
        }
        return ok

    failures: list[str] = []
    if not check(
        "GROSS_EXPOSURE",
        report.gross_notional + notional,
        cfg.max_gross_exposure_pct,
        "total open notional",
    ):
        failures.append(
            f"gross exposure would reach {(report.gross_notional + notional):.2f} "
            f"against a {equity * cfg.max_gross_exposure_pct / 100.0:.2f} cap"
        )
    if not check(
        "SYMBOL_EXPOSURE",
        report.by_symbol.get(symbol, 0.0) + notional,
        cfg.max_symbol_exposure_pct,
        f"notional on {symbol}",
    ):
        failures.append(f"{symbol} exposure would exceed its cap")
    for code in (base, quote):
        if not check(
            f"CURRENCY_EXPOSURE_{code}",
            report.by_currency.get(code, 0.0) + notional,
            cfg.max_currency_exposure_pct,
            f"notional in {code}",
        ):
            failures.append(f"{code} exposure would exceed its cap")

    return {
        "ok": not failures,
        "code": "" if not failures else "EXPOSURE_LIMIT",
        "message": "; ".join(failures),
        "notional": round(notional, 2),
        "checks": checks,
    }

