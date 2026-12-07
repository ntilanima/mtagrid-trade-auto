"""Supported instruments, timeframes and pip metadata."""

from __future__ import annotations

from dataclasses import dataclass

TIMEFRAMES: dict[str, int] = {
    "M1": 1,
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
    #: Units in one lot. This is per instrument, never one global assumption:
    #: 100,000 for an FX pair, 100 troy ounces for gold. A single 100,000 for
    #: everything would price one lot of XAUUSD at ~$240M and size every gold
    #: trade a thousand times too large.
    contract_size: float = 100_000.0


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
        #: Gold. Two decimals, quoted in USD, one lot = 100 oz. The pip is 0.10,
        #: the convention retail platforms use for XAUUSD: a $0.10 move on 100 oz
        #: is $10, which is one FX pip's value, and a "$5 stop" reads as 50 pips
        #: rather than 500. Sizing uses ``contract_size`` (100), not this table's
        #: default, so one lot is $240k of metal rather than $24bn.
        Instrument("XAUUSD", "XAU", "USD", 0.1, 2, contract_size=100.0),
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
