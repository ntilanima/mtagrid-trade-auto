"""Supported instruments, timeframes and pip metadata."""

from __future__ import annotations

from dataclasses import dataclass

TIMEFRAMES: dict[str, int] = {
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1440,
}


@dataclass(frozen=True)
class Instrument:
    symbol: str
    base: str
    quote: str
    pip_size: float
    digits: int


INSTRUMENTS: dict[str, Instrument] = {
    item.symbol: item
    for item in (
        Instrument("EURUSD", "EUR", "USD", 0.0001, 5),
        Instrument("GBPUSD", "GBP", "USD", 0.0001, 5),
        Instrument("USDJPY", "USD", "JPY", 0.01, 3),
        Instrument("USDCHF", "USD", "CHF", 0.0001, 5),
        Instrument("AUDUSD", "AUD", "USD", 0.0001, 5),
        Instrument("USDCAD", "USD", "CAD", 0.0001, 5),
        Instrument("NZDUSD", "NZD", "USD", 0.0001, 5),
    )
}

SUPPORTED_SYMBOLS: tuple[str, ...] = tuple(INSTRUMENTS)
SUPPORTED_TIMEFRAMES: tuple[str, ...] = tuple(TIMEFRAMES)


def normalise_symbol(symbol: str) -> str:
    value = (symbol or "").strip().upper()
    if value not in INSTRUMENTS:
        raise ValueError(
            f"Unsupported symbol {symbol!r}. Supported: {', '.join(SUPPORTED_SYMBOLS)}"
        )
    return value


def normalise_timeframe(timeframe: str) -> str:
    value = (timeframe or "").strip().upper()
    if value not in TIMEFRAMES:
        raise ValueError(
            f"Unsupported timeframe {timeframe!r}. Supported: {', '.join(SUPPORTED_TIMEFRAMES)}"
        )
    return value


def timeframe_minutes(timeframe: str) -> int:
    return TIMEFRAMES[normalise_timeframe(timeframe)]


def get_instrument(symbol: str) -> Instrument:
    return INSTRUMENTS[normalise_symbol(symbol)]
