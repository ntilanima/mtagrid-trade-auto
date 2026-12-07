"""Tests for the read-only cTrader trendbar transport.

The socket is scripted, so these tests exercise the real framing, request
sequence, rate limiting, retry policy and candle conversion without touching
the network.  Failures must surface as errors; candles are never fabricated.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pandas as pd
import pytest

from app.broker.ctrader import (
    CTraderAPIError,
    CTraderError,
    CTraderJSONTransport,
    CTraderProtocolError,
    CTraderReadOnlyProvider,
    CTraderTransportUnavailable,
)
from app.broker.ctrader_protocol import (
    ALLOWED_REQUEST_TYPES,
    PRICE_SCALE,
    PROTO_OA_ACCOUNT_AUTH_REQ,
    PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_APPLICATION_AUTH_REQ,
    PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_GET_TRENDBARS_REQ,
    PROTO_OA_GET_TRENDBARS_RES,
    RateLimiter,
    build_trendbars_frame,
    decode_message,
    drop_unclosed_bars,
    encode_request,
    read_frame,
    trendbar_period,
    trendbar_to_candle,
)
from app.config import Settings

ACCOUNT_ID = 1234567
SECRET = "super-secret-client-secret"
TOKEN = "super-secret-access-token"


# --- helpers ------------------------------------------------------------
def config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_client_id="client-id",
        ctrader_client_secret=SECRET,
        ctrader_access_token=TOKEN,
        ctrader_account_id=str(ACCOUNT_ID),
        ctrader_transport_enabled=True,
        ctrader_symbol_ids="EURUSD=1,GBPUSD=2",
        ctrader_max_retries=2,
    )
    values.update(overrides)
    return Settings(**values)


def frame(payload_type: int, payload: dict, client_msg_id: str | None = None) -> bytes:
    body = json.dumps(
        {"clientMsgId": client_msg_id, "payloadType": payload_type, "payload": payload}
    ).encode("utf-8")
    return len(body).to_bytes(4, "big") + body


def trendbar(when: pd.Timestamp, *, low: int = 108_500) -> dict:
    return {
        "low": low,
        "deltaOpen": 10,
        "deltaHigh": 40,
        "deltaClose": 20,
        "volume": 250,
        "utcTimestampInMinutes": int(when.timestamp() // 60),
    }


def floor_minutes(moment: datetime, minutes: int) -> pd.Timestamp:
    stamp = pd.Timestamp(moment).tz_convert("UTC").floor(f"{minutes}min")
    return stamp


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class FakeConnection:
    def __init__(self, server: "FakeServer") -> None:
        self.server = server
        self.buffer = b""
        self.closed = False

    def send(self, data: bytes) -> None:
        length = int.from_bytes(data[:4], "big")
        assert length == len(data) - 4, "frame length prefix is wrong"
        self.buffer += self.server.respond(json.loads(data[4:].decode("utf-8")))

    def recv_exact(self, size: int) -> bytes:
        if len(self.buffer) < size:
            raise ConnectionError("stub server closed the connection")
        chunk, self.buffer = self.buffer[:size], self.buffer[size:]
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeServer:
    """Scripted cTrader proxy: auth handshakes and trendbar responses."""

    def __init__(
        self,
        bars: list[dict] | None = None,
        *,
        error_sequence: list[str] | None = None,
        fail_sends: int = 0,
        silent: bool = False,
        heartbeat: bool = False,
    ) -> None:
        self.bars = list(bars or [])
        self.error_sequence = list(error_sequence or [])
        self.fail_sends = fail_sends
        self.silent = silent
        self.heartbeat = heartbeat
        self.requests: list[dict] = []
        self.connections: list[FakeConnection] = []

    def connection_factory(self) -> FakeConnection:
        connection = FakeConnection(self)
        self.connections.append(connection)
        return connection

    def respond(self, message: dict) -> bytes:
        self.requests.append(message)
        payload_type = message["payloadType"]
        message_id = message.get("clientMsgId")

        if self.silent:
            return b""
        if payload_type == PROTO_OA_APPLICATION_AUTH_REQ:
            return frame(PROTO_OA_APPLICATION_AUTH_RES, {"payloadType": 2101}, message_id)
        if payload_type == PROTO_OA_ACCOUNT_AUTH_REQ:
            return frame(
                PROTO_OA_ACCOUNT_AUTH_RES,
                {"payloadType": 2103, "ctidTraderAccountId": ACCOUNT_ID},
                message_id,
            )
        if payload_type == PROTO_OA_GET_TRENDBARS_REQ:
            if self.fail_sends:
                self.fail_sends -= 1
                raise ConnectionError("simulated connection reset")
            if self.error_sequence:
                code = self.error_sequence.pop(0)
                return frame(
                    50,
                    {"payloadType": 50, "errorCode": code, "description": "stub error"},
                    message_id,
                )
            prefix = frame(51, {"payloadType": 51}) if self.heartbeat else b""
            return prefix + frame(
                PROTO_OA_GET_TRENDBARS_RES,
                {"payloadType": 2138, "symbolId": 1, "period": 9, "trendbar": self.bars},
                message_id,
            )
        raise AssertionError(f"adapter sent an unexpected payload type: {payload_type}")

    def requests_of(self, payload_type: int) -> list[dict]:
        return [item for item in self.requests if item["payloadType"] == payload_type]


def build_transport(server: FakeServer, cfg: Settings | None = None) -> CTraderJSONTransport:
    clock = FakeClock()
    return CTraderJSONTransport(
        cfg or config(),
        connection_factory=server.connection_factory,
        clock=clock,
        sleep=clock.sleep,
        backoff_base=0.25,
    )


class FakeTransport:
    """Stands in for the socket transport in provider tests."""

    def __init__(self, bars: list[dict]) -> None:
        self.bars = bars
        self.calls: list[tuple] = []

    def get_trendbars(self, symbol_id, timeframe, limit=300, end=None):
        self.calls.append((symbol_id, timeframe, limit, end))
        return self.bars


# --- framing ------------------------------------------------------------
def test_request_framing_roundtrip():
    payload = {"symbolId": 1, "count": 5}
    encoded = encode_request(PROTO_OA_GET_TRENDBARS_REQ, payload, "msg-1")
    length = int.from_bytes(encoded[:4], "big")
    assert length == len(encoded) - 4

    inbound = read_frame(_PrefixReader(encoded))
    assert inbound.payload_type == PROTO_OA_GET_TRENDBARS_REQ
    assert inbound.payload == payload
    assert inbound.client_msg_id == "msg-1"


class _PrefixReader:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def recv_exact(self, size: int) -> bytes:
        chunk, self.data = self.data[:size], self.data[size:]
        if len(chunk) != size:
            raise ConnectionError("short read")
        return chunk


def test_adapter_refuses_order_payload_types():
    with pytest.raises(CTraderProtocolError):
        encode_request(2106, {"symbolId": 1}, "order-attempt")  # ProtoOANewOrderReq
    assert PROTO_OA_GET_TRENDBARS_REQ in ALLOWED_REQUEST_TYPES
    for forbidden in (2106, 2108, 2110, 2112):
        assert forbidden not in ALLOWED_REQUEST_TYPES


def test_decode_rejects_malformed_frames():
    with pytest.raises(CTraderProtocolError):
        decode_message(b"not json")
    with pytest.raises(CTraderProtocolError):
        decode_message(json.dumps({"payload": {}}).encode())
    with pytest.raises(CTraderProtocolError):
        decode_message(json.dumps({"payloadType": 50, "payload": []}).encode())


def test_oversized_frame_length_is_rejected():
    header = (2**32 - 1).to_bytes(4, "big")
    with pytest.raises(CTraderProtocolError):
        read_frame(_PrefixReader(header))


# --- trendbar conversion ------------------------------------------------
def test_trendbar_prices_are_reconstructed_from_low_and_deltas():
    moment = pd.Timestamp("2025-01-06T10:00:00Z")
    candle = trendbar_to_candle(trendbar(moment), digits=5)

    assert candle is not None
    assert candle["low"] == pytest.approx(1.085)
    assert candle["open"] == pytest.approx(1.08510)
    assert candle["close"] == pytest.approx(1.08520)
    assert candle["high"] == pytest.approx(1.08540)
    assert candle["volume"] == 250
    assert candle["timestamp"] == moment
    assert PRICE_SCALE == 100_000


@pytest.mark.parametrize(
    "broken",
    [
        {},
        {"low": 0, "utcTimestampInMinutes": 1},
        {"low": -5, "utcTimestampInMinutes": 1},
        {"low": 100_000, "utcTimestampInMinutes": 0},
        {"low": 100_000, "utcTimestampInMinutes": 1, "deltaHigh": -1},
        {"low": "abc", "utcTimestampInMinutes": 1},
    ],
)
def test_invalid_trendbars_are_dropped_not_invented(broken):
    assert trendbar_to_candle(broken, digits=5) is None


def test_trendbar_frame_is_sorted_deduplicated_and_labelled():
    early = pd.Timestamp("2025-01-06T09:00:00Z")
    late = pd.Timestamp("2025-01-06T10:00:00Z")
    bars = [trendbar(late), trendbar(early), trendbar(late)]
    frame = build_trendbars_frame(bars, "EURUSD", "H1", "ctrader", digits=5)

    assert len(frame) == 2
    assert frame["timestamp"].is_monotonic_increasing
    assert frame["source"].unique().tolist() == ["ctrader"]
    assert frame["symbol"].unique().tolist() == ["EURUSD"]
    assert frame["timeframe"].unique().tolist() == ["H1"]
    assert validate_columns(frame)


def validate_columns(frame: pd.DataFrame) -> bool:
    required = {"timestamp", "open", "high", "low", "close", "volume", "symbol", "timeframe", "source"}
    return required.issubset(frame.columns)


def test_unclosed_candle_is_removed():
    now = datetime.now(timezone.utc)
    current = floor_minutes(now, 60)
    previous = current - pd.Timedelta(hours=2)
    frame = build_trendbars_frame(
        [trendbar(previous), trendbar(current)], "EURUSD", "H1", "ctrader", digits=5
    )

    trimmed = drop_unclosed_bars(frame, "H1", now)
    assert len(trimmed) == 1
    assert trimmed["timestamp"].iloc[0] == previous


def test_timeframe_period_mapping_covers_every_supported_timeframe():
    from app.market_data.instruments import SUPPORTED_TIMEFRAMES

    assert trendbar_period("H1") == 9
    assert trendbar_period("m5") == 5
    assert trendbar_period("M1") == 1
    assert trendbar_period("D1") == 12
    #: Every frame the platform models must be requestable from this transport, or
    #: the console would offer a timeframe the feed can only refuse.
    assert {frame: trendbar_period(frame) for frame in SUPPORTED_TIMEFRAMES}
    with pytest.raises(CTraderError):
        trendbar_period("M2")


# --- rate limiting ------------------------------------------------------
def test_rate_limiter_paces_requests():
    clock = FakeClock()
    limiter = RateLimiter(5.0, clock=clock, sleep=clock.sleep)

    waits = [limiter.acquire() for _ in range(3)]

    assert waits[0] == pytest.approx(0.0)
    assert waits[1] == pytest.approx(0.2)
    assert waits[2] == pytest.approx(0.2)
    assert clock.slept == pytest.approx([0.2, 0.2])
    assert limiter.waits == 2


def test_rate_limiter_rejects_invalid_rate():
    with pytest.raises(ValueError):
        RateLimiter(0)


def test_transport_paces_every_message():
    clock = FakeClock()
    limiter = RateLimiter(5.0, clock=clock, sleep=clock.sleep)
    server = FakeServer([trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))])
    transport = CTraderJSONTransport(
        config(),
        connection_factory=server.connection_factory,
        limiter=limiter,
        clock=clock,
        sleep=clock.sleep,
    )

    transport.get_trendbars(1, "H1", limit=5)

    # application auth, account auth and one trendbar request
    assert transport.requests_sent == 3
    assert len(clock.slept) == 2


# --- transport behaviour ------------------------------------------------
def test_transport_authenticates_and_requests_trendbars():
    end = datetime(2025, 6, 1, tzinfo=timezone.utc)
    server = FakeServer([trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))])
    transport = build_transport(server)

    bars = transport.get_trendbars(2, "H1", limit=42, end=end)

    assert len(bars) == 1
    application_auth = server.requests_of(PROTO_OA_APPLICATION_AUTH_REQ)[0]["payload"]
    assert application_auth == {"clientId": "client-id", "clientSecret": SECRET}

    account_auth = server.requests_of(PROTO_OA_ACCOUNT_AUTH_REQ)[0]["payload"]
    assert account_auth == {"ctidTraderAccountId": ACCOUNT_ID, "accessToken": TOKEN}

    trendbar_request = server.requests_of(PROTO_OA_GET_TRENDBARS_REQ)[0]["payload"]
    assert trendbar_request["symbolId"] == 2
    assert trendbar_request["period"] == 9
    assert trendbar_request["count"] == 42
    assert trendbar_request["ctidTraderAccountId"] == ACCOUNT_ID
    assert trendbar_request["toTimestamp"] == int(end.timestamp() * 1000)


def test_transport_ignores_heartbeats():
    server = FakeServer([trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))], heartbeat=True)
    bars = build_transport(server).get_trendbars(1, "H1", limit=3)
    assert len(bars) == 1


def test_transport_retries_after_connection_reset():
    bars = [trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))]
    server = FakeServer(bars, fail_sends=1)
    transport = build_transport(server)

    result = transport.get_trendbars(1, "H1", limit=3)

    assert len(result) == 1
    assert len(server.connections) == 2
    assert transport.connects == 2
    assert server.connections[0].closed is True


def test_transport_retries_rate_limit_errors_on_the_same_connection():
    bars = [trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))]
    server = FakeServer(bars, error_sequence=["REQUEST_FREQUENCY_EXCEEDED"])
    transport = build_transport(server)

    assert len(transport.get_trendbars(1, "H1", limit=3)) == 1
    assert len(server.connections) == 1
    assert len(server.requests_of(PROTO_OA_GET_TRENDBARS_REQ)) == 2


def test_non_retryable_api_error_is_raised_without_retry():
    server = FakeServer([], error_sequence=["INVALID_REQUEST"])
    transport = build_transport(server)

    with pytest.raises(CTraderAPIError) as excinfo:
        transport.get_trendbars(1, "H1", limit=3)

    assert excinfo.value.code == "INVALID_REQUEST"
    assert excinfo.value.retryable is False
    assert len(server.requests_of(PROTO_OA_GET_TRENDBARS_REQ)) == 1


def test_transport_gives_up_after_configured_attempts():
    server = FakeServer([], silent=True)
    transport = build_transport(server, config(ctrader_max_retries=1))

    with pytest.raises(CTraderError) as excinfo:
        transport.get_trendbars(1, "H1", limit=3)

    assert "2 attempt" in str(excinfo.value)
    assert len(server.connections) == 2


def test_credentials_never_appear_in_errors_or_requests_logged():
    server = FakeServer([], error_sequence=["INVALID_REQUEST"])
    transport = build_transport(server)

    with pytest.raises(CTraderAPIError) as excinfo:
        transport.get_trendbars(1, "H1", limit=3)

    message = str(excinfo.value)
    assert SECRET not in message
    assert TOKEN not in message


def test_transport_account_id_must_be_numeric():
    transport = build_transport(FakeServer(), config(ctrader_account_id="not-a-number"))
    with pytest.raises(CTraderError):
        transport.get_trendbars(1, "H1", limit=3)


def test_transport_has_no_order_capability():
    transport = build_transport(FakeServer())
    public = {name for name in dir(transport) if not name.startswith("_")}
    for forbidden in ("place_order", "new_order", "close_position", "modify_position", "withdraw"):
        assert forbidden not in public


# --- provider -----------------------------------------------------------
def make_provider(bars: list[dict], cfg: Settings | None = None):
    fake = FakeTransport(bars)
    provider = CTraderReadOnlyProvider(cfg or config(), transport=fake)
    return provider, fake


def test_provider_returns_labelled_real_candles():
    moment = pd.Timestamp("2025-01-06T10:00:00Z")
    provider, fake = make_provider([trendbar(moment)])

    frame = provider.fetch_candles("EURUSD", "H1", limit=20)

    assert fake.calls == [(1, "H1", 20, None)]
    assert frame["source"].unique().tolist() == ["ctrader"]
    assert frame["symbol"].unique().tolist() == ["EURUSD"]
    assert frame["timeframe"].unique().tolist() == ["H1"]
    assert len(frame) == 1
    assert provider.is_synthetic is False


def test_provider_drops_the_forming_candle():
    now = datetime.now(timezone.utc)
    current = floor_minutes(now, 60)
    previous = current - pd.Timedelta(hours=2)
    provider, _ = make_provider([trendbar(previous), trendbar(current)])

    frame = provider.fetch_candles("EURUSD", "H1", limit=10)

    assert len(frame) == 1
    assert frame["timestamp"].iloc[0] == previous


def test_provider_requires_explicit_transport_opt_in():
    provider, _ = make_provider(
        [trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))],
        config(ctrader_transport_enabled=False),
    )
    with pytest.raises(CTraderTransportUnavailable):
        provider.fetch_candles("EURUSD", "H1", limit=10)


def test_provider_requires_a_configured_symbol_id():
    provider, _ = make_provider([], config(ctrader_symbol_ids="GBPUSD=2"))
    with pytest.raises(CTraderError) as excinfo:
        provider.fetch_candles("EURUSD", "H1", limit=10)
    assert "CTRADER_SYMBOL_IDS" in str(excinfo.value)


def test_provider_rejects_a_malformed_symbol_map():
    provider, _ = make_provider([], config(ctrader_symbol_ids="EURUSD"))
    with pytest.raises(CTraderError) as excinfo:
        provider.fetch_candles("EURUSD", "H1", limit=10)
    assert "Invalid CTRADER_SYMBOL_IDS" in str(excinfo.value)


def test_provider_raises_when_no_candles_are_returned():
    provider, _ = make_provider([])
    with pytest.raises(CTraderError) as excinfo:
        provider.fetch_candles("EURUSD", "H1", limit=10)
    assert "no closed" in str(excinfo.value).lower()


def test_provider_health_reports_transport_state():
    enabled = CTraderReadOnlyProvider(config(), transport=FakeTransport([]))
    health = enabled.health()
    assert health.simulated is False
    # Configured is not connected: nothing has been fetched on this instance.
    assert health.verified is False
    assert health.healthy is False
    assert "NOT verified" in health.detail

    disabled = CTraderReadOnlyProvider(
        config(ctrader_transport_enabled=False), transport=FakeTransport([])
    )
    assert "disabled" in disabled.health().detail
    assert disabled.health().healthy is False


def test_symbol_map_parsing():
    cfg = config(ctrader_symbol_ids=" eurusd=1 , GBPUSD=2 ,")
    assert cfg.ctrader_symbol_map == {"EURUSD": 1, "GBPUSD": 2}

    with pytest.raises(ValueError):
        config(ctrader_symbol_ids="EURUSD=x").ctrader_symbol_map
    with pytest.raises(ValueError):
        config(ctrader_symbol_ids="EURUSD=0").ctrader_symbol_map
