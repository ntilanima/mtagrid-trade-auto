"""cTrader Open API wire protocol helpers (read-only usage only).

The Open API proxy speaks length-prefixed JSON over TLS.  Each frame is a
4-byte big-endian length followed by a JSON object::

    {"clientMsgId": "...", "payloadType": 2137, "payload": {...}}

Only the handful of messages needed to authenticate an application, authorise
a *demo* account and request historical trendbars are modelled here.  No
order, position or funding payload type is defined, and none may be added:
:data:`ALLOWED_REQUEST_TYPES` is the allow-list the transport enforces.

Prices arrive as integers scaled by :data:`PRICE_SCALE`, with high/open/close
expressed as deltas above the bar's low.
"""

from __future__ import annotations

import json
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

import pandas as pd

from app.market_data.base import CANDLE_COLUMNS, ProviderError
from app.market_data.instruments import TIMEFRAMES

# --- payload types ------------------------------------------------------
PAYLOAD_TYPE_ERROR = 50
PAYLOAD_TYPE_HEARTBEAT = 51
PROTO_OA_APPLICATION_AUTH_REQ = 2100
PROTO_OA_APPLICATION_AUTH_RES = 2101
PROTO_OA_ACCOUNT_AUTH_REQ = 2102
PROTO_OA_ACCOUNT_AUTH_RES = 2103
PROTO_OA_ASSET_LIST_REQ = 2112
PROTO_OA_ASSET_LIST_RES = 2113
PROTO_OA_TRADER_REQ = 2121
PROTO_OA_TRADER_RES = 2122
PROTO_OA_GET_TRENDBARS_REQ = 2137
PROTO_OA_GET_TRENDBARS_RES = 2138

#: The only request types the market-data adapter is allowed to send.
ALLOWED_REQUEST_TYPES = frozenset(
    {
        PROTO_OA_APPLICATION_AUTH_REQ,
        PROTO_OA_ACCOUNT_AUTH_REQ,
        PROTO_OA_GET_TRENDBARS_REQ,
    }
)

#: The only request types the read-only account transport may send.  It is a
#: separate allow-list on a separate session: market data cannot read account
#: information and account monitoring cannot read candles.  Order, amend,
#: close, cancel and funding payload types are deliberately absent.
ACCOUNT_REQUEST_TYPES = frozenset(
    {
        PROTO_OA_APPLICATION_AUTH_REQ,
        PROTO_OA_ACCOUNT_AUTH_REQ,
        PROTO_OA_ASSET_LIST_REQ,
        PROTO_OA_TRADER_REQ,
    }
)

#: cTrader ``ProtoOATrendbarPeriod`` values for the supported timeframes.
#: Application timeframe -> cTrader ``ProtoOATrendbarPeriod``. The enum keeps
#: counting below M5 (M1 = 1, M2 = 2, M3 = 3, M4 = 4); only the periods this
#: platform models are listed, and M1 is the one of those an operator can now ask
#: for. A frame missing here is refused by name rather than sent as something else.
TRENDBAR_PERIODS: dict[str, int] = {
    "M1": 1,
    "M5": 5,
    "M15": 7,
    "M30": 8,
    "H1": 9,
    "H4": 10,
    "D1": 12,
}

#: Trendbar prices are integers of price * 100000.
PRICE_SCALE = 100_000

#: Guard against a malformed or hostile length header.
MAX_FRAME_BYTES = 8 * 1024 * 1024

#: Server error codes worth retrying after a backoff.
RETRYABLE_ERROR_CODES = frozenset(
    {
        "REQUEST_FREQUENCY_EXCEEDED",
        "TIMEOUT_ERROR",
        "INTERNAL_ERROR",
        "SERVER_BUSY",
        "MAINTENANCE",
    }
)


# --- errors -------------------------------------------------------------
class CTraderError(ProviderError):
    """Base error for the cTrader adapter."""


class CTraderNotAuthorised(CTraderError):
    """Raised when API approval or credentials are missing."""


class CTraderTransportUnavailable(CTraderError):
    """Raised when the read-only transport is disabled in configuration."""


class CTraderProtocolError(CTraderError):
    """Raised when a frame cannot be encoded or decoded."""

    retryable = False


class CTraderTimeout(CTraderProtocolError):
    """Raised when the proxy does not answer within the configured timeout."""

    retryable = True


class CTraderAPIError(CTraderError):
    """Raised when the proxy returns a ``ProtoErrorRes``."""

    def __init__(self, code: str, description: str = "") -> None:
        self.code = code
        self.description = description
        self.retryable = code in RETRYABLE_ERROR_CODES
        message = f"cTrader API error {code}"
        if description:
            message = f"{message}: {description}"
        super().__init__(message)


# --- framing ------------------------------------------------------------
@dataclass(frozen=True)
class InboundMessage:
    payload_type: int
    payload: dict
    client_msg_id: str | None = None


def encode_request(payload_type: int, payload: dict, client_msg_id: str) -> bytes:
    """Serialise one request into a length-prefixed JSON frame."""

    if payload_type not in ALLOWED_REQUEST_TYPES:
        raise CTraderProtocolError(
            f"Refusing to send payload type {payload_type}; the adapter is read-only"
        )
    body = json.dumps(
        {
            "clientMsgId": client_msg_id,
            "payloadType": payload_type,
            "payload": payload,
        },
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    if not body or len(body) > MAX_FRAME_BYTES:
        raise CTraderProtocolError("Encoded cTrader frame has an invalid length")
    return struct.pack(">I", len(body)) + body


def decode_message(body: bytes) -> InboundMessage:
    """Parse one JSON frame body into an :class:`InboundMessage`."""

    try:
        message = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CTraderProtocolError("cTrader sent a frame that is not valid JSON") from exc
    if not isinstance(message, dict):
        raise CTraderProtocolError("cTrader frame is not a JSON object")

    payload_type = message.get("payloadType")
    if not isinstance(payload_type, int) or isinstance(payload_type, bool):
        raise CTraderProtocolError("cTrader frame is missing an integer payloadType")

    payload = message.get("payload")
    if isinstance(payload, str):
        # Tolerate double-encoded payloads; never trust them as-is.
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise CTraderProtocolError("cTrader payload is not valid JSON") from exc
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise CTraderProtocolError("cTrader payload is not a JSON object")

    client_msg_id = message.get("clientMsgId")
    if client_msg_id is not None and not isinstance(client_msg_id, str):
        client_msg_id = str(client_msg_id)
    return InboundMessage(payload_type, payload, client_msg_id)


def read_frame(connection) -> InboundMessage:
    """Read one length-prefixed frame from ``connection``."""

    header = connection.recv_exact(4)
    (length,) = struct.unpack(">I", header)
    if length == 0 or length > MAX_FRAME_BYTES:
        raise CTraderProtocolError(f"cTrader frame length {length} is out of bounds")
    return decode_message(connection.recv_exact(length))


# --- trendbars ----------------------------------------------------------
def trendbar_period(timeframe: str) -> int:
    """Map an application timeframe to its cTrader period value."""

    period = TRENDBAR_PERIODS.get((timeframe or "").strip().upper())
    if period is None:
        raise CTraderError(
            f"cTrader does not provide {timeframe!r}. Supported: "
            + ", ".join(TRENDBAR_PERIODS)
        )
    return period


def trendbar_to_candle(bar: dict, digits: int) -> dict | None:
    """Convert one ``ProtoOATrendbar`` to an OHLCV row, or ``None`` if invalid.

    Nothing is invented: a bar with missing or inconsistent fields is dropped
    so the data-quality layer can report the resulting gap.
    """

    if not isinstance(bar, dict):
        return None
    try:
        low_raw = int(bar["low"])
        delta_open = int(bar.get("deltaOpen", 0))
        delta_close = int(bar.get("deltaClose", 0))
        delta_high = int(bar.get("deltaHigh", 0))
        minutes = int(bar["utcTimestampInMinutes"])
        volume = float(bar.get("volume", 0) or 0)
    except (KeyError, TypeError, ValueError):
        return None

    if low_raw <= 0 or min(delta_open, delta_close, delta_high) < 0:
        return None
    if minutes <= 0 or volume < 0:
        return None

    low = low_raw / PRICE_SCALE
    open_ = (low_raw + delta_open) / PRICE_SCALE
    close = (low_raw + delta_close) / PRICE_SCALE
    high = (low_raw + delta_high) / PRICE_SCALE
    if high < max(open_, close) or low > min(open_, close):
        return None

    timestamp = pd.Timestamp(minutes * 60, unit="s", tz="UTC")
    return {
        "timestamp": timestamp,
        "open": round(open_, digits),
        "high": round(high, digits),
        "low": round(low, digits),
        "close": round(close, digits),
        "volume": volume,
    }


def build_trendbars_frame(
    bars: list[dict],
    symbol: str,
    timeframe: str,
    source: str,
    digits: int,
) -> pd.DataFrame:
    """Return a sorted, duplicate-free OHLCV frame from trendbars."""

    rows = []
    for bar in bars or []:
        candle = trendbar_to_candle(bar, digits)
        if candle is not None:
            rows.append(candle)

    frame = pd.DataFrame(rows, columns=CANDLE_COLUMNS)
    if frame.empty:
        return frame

    frame = (
        frame.sort_values("timestamp")
        .drop_duplicates(subset="timestamp", keep="last")
        .reset_index(drop=True)
    )
    frame["symbol"] = symbol
    frame["timeframe"] = timeframe
    frame["source"] = source
    return frame


def drop_unclosed_bars(
    frame: pd.DataFrame,
    timeframe: str,
    now: datetime,
) -> pd.DataFrame:
    """Remove the in-progress candle (its close time is still in the future)."""

    if frame.empty:
        return frame
    # ``TRENDBAR_PERIODS`` holds cTrader enum values (H1 = 9), not minutes.
    minutes = TIMEFRAMES.get(timeframe.upper())
    if minutes is None:
        return frame
    close_times = frame["timestamp"] + pd.Timedelta(minutes=minutes)
    return frame.loc[close_times <= pd.Timestamp(now)].reset_index(drop=True)


# --- rate limiting ------------------------------------------------------
class RateLimiter:
    """Minimum-interval pacer for a single cTrader connection.

    cTrader asks clients to stay at or below roughly five messages per second
    per connection.  Requests are paced rather than dropped, and the sleep
    function is injectable so tests never wait in real time.
    """

    def __init__(
        self,
        max_per_second: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_per_second <= 0:
            raise ValueError("max_per_second must be greater than zero")
        self.max_per_second = float(max_per_second)
        self._interval = 1.0 / float(max_per_second)
        self._clock = clock
        self._sleep = sleep
        self._next_at = 0.0
        self._lock = threading.Lock()
        self.waits = 0

    def acquire(self) -> float:
        """Block until a request is allowed and return the seconds waited."""

        with self._lock:
            now = self._clock()
            wait = self._next_at - now
            if wait > 0:
                self._sleep(wait)
                self.waits += 1
                now = self._clock()
            self._next_at = max(now, self._next_at) + self._interval
            return max(wait, 0.0)


# --- account money helpers ----------------------------------------------
#: cTrader publishes ``moneyDigits`` as the exponent applied to monetary
#: integers.  ``2`` is common but never assumed: a payload that omits it leaves
#: the value *unavailable* rather than silently dividing by 100.
MAX_MONEY_DIGITS = 8


def normalise_money_digits(value) -> int | None:
    """Validate a ``moneyDigits`` value, or return ``None`` when absent."""

    if value is None:
        return None
    if isinstance(value, bool):
        raise CTraderProtocolError("cTrader moneyDigits is not an integer")
    try:
        digits = int(value)
    except (TypeError, ValueError) as exc:
        raise CTraderProtocolError("cTrader moneyDigits is not an integer") from exc
    if isinstance(value, float) and not value.is_integer():
        raise CTraderProtocolError("cTrader moneyDigits is not a whole number")
    if digits < 0 or digits > MAX_MONEY_DIGITS:
        raise CTraderProtocolError(
            f"cTrader moneyDigits {digits} is outside 0..{MAX_MONEY_DIGITS}"
        )
    return digits


def scaled_money(value, money_digits: int | None) -> float | None:
    """Convert a cTrader monetary integer using ``moneyDigits``.

    Returns ``None`` when either side is missing so callers can display
    "Unavailable" instead of inventing a balance or assuming two decimals.
    """

    if value is None or money_digits is None:
        return None
    if isinstance(value, bool):
        raise CTraderProtocolError("cTrader monetary value is not an integer")
    try:
        raw = int(value)
    except (TypeError, ValueError) as exc:
        raise CTraderProtocolError("cTrader monetary value is not an integer") from exc
    if isinstance(value, float) and not value.is_integer():
        raise CTraderProtocolError("cTrader monetary value is not a whole number")
    return round(raw / (10**money_digits), money_digits)


def mask_account_id(value) -> str:
    """Mask a cTrader account id so only its last four digits are visible."""

    text = str(value or "").strip()
    if not text:
        return ""
    tail = text[-4:] if len(text) >= 4 else text
    return f"****{tail}"


def asset_map(payload: dict) -> dict[int, dict]:
    """Index ``ProtoOAAssetListRes`` assets by ``assetId``."""

    rows = payload.get("asset") or []
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise CTraderProtocolError("cTrader asset list is not a list")
    assets: dict[int, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            asset_id = int(row["assetId"])
        except (KeyError, TypeError, ValueError):
            continue
        assets[asset_id] = row
    return assets


def asset_currency(assets: dict[int, dict], asset_id) -> str | None:
    """Resolve a deposit ``assetId`` to its ISO-style asset name."""

    if asset_id is None:
        return None
    try:
        key = int(asset_id)
    except (TypeError, ValueError) as exc:
        raise CTraderProtocolError("cTrader depositAssetId is not an integer") from exc
    row = assets.get(key)
    if not row:
        return None
    name = str(row.get("name") or "").strip()
    if not name:
        name = str(row.get("displayName") or "").strip()
    return name.upper() or None
