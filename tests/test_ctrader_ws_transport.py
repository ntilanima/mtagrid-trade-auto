"""Tests for the read-only cTrader WebSocket-JSON transport.

The WebSocket is scripted, so these tests exercise the real frame encoding,
request sequence, rate limiting, retry policy, limit handling and candle
conversion without touching the network.  Failures must surface as errors;
candles are never fabricated.

Spotware serves JSON only on ``wss://<host>:5036``; JSON sent to the Protobuf
port (5035) is dropped by the proxy, which is why this transport exists.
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
    CTraderWebSocketTransport,
)
from app.broker.ctrader_protocol import (
    ALLOWED_REQUEST_TYPES,
    PROTO_OA_ACCOUNT_AUTH_REQ,
    PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_APPLICATION_AUTH_REQ,
    PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_GET_TRENDBARS_REQ,
    PROTO_OA_GET_TRENDBARS_RES,
    decode_message,
)
from app.broker.ctrader_ws_transport import (
    DEFAULT_WEBSOCKET_PORT,
    encode_websocket_request,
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
        ctrader_transport_kind="websocket",
        ctrader_ws_port=DEFAULT_WEBSOCKET_PORT,
        ctrader_symbol_ids="EURUSD=1,GBPUSD=2",
        ctrader_max_retries=2,
    )
    values.update(overrides)
    return Settings(**values)


def text_frame(payload_type: int, payload: dict, client_msg_id: str | None = None) -> str:
    return json.dumps(
        {"clientMsgId": client_msg_id, "payloadType": payload_type, "payload": payload}
    )


def trendbar(when: pd.Timestamp, *, low: int = 108_500) -> dict:
    return {
        "low": low,
        "deltaOpen": 10,
        "deltaHigh": 40,
        "deltaClose": 20,
        "volume": 250,
        "utcTimestampInMinutes": int(when.timestamp() // 60),
    }


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

class FakeWebSocket:
    """One scripted client socket; replies are queued as JSON text frames."""

    def __init__(self, server: "FakeServer") -> None:
        self.server = server
        self.buffer: list[str] = []
        self.closed = False

    def send(self, text: str) -> None:
        message = json.loads(text)
        assert isinstance(message.get("payloadType"), int)
        for reply in self.server.respond(message):
            self.buffer.append(reply)

    def recv(self, timeout: float) -> str:
        assert timeout > 0, "the transport must ask for a positive timeout"
        if not self.buffer:
            raise TimeoutError("no reply from the stub proxy")
        return self.buffer.pop(0)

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
        stale_reply: bool = False,
    ) -> None:
        self.bars = list(bars or [])
        self.error_sequence = list(error_sequence or [])
        self.fail_sends = fail_sends
        self.silent = silent
        self.heartbeat = heartbeat
        self.stale_reply = stale_reply
        self.requests: list[dict] = []
        self.connections: list[FakeWebSocket] = []

    def connection_factory(self) -> FakeWebSocket:
        connection = FakeWebSocket(self)
        self.connections.append(connection)
        return connection

    def respond(self, message: dict) -> list[str]:
        self.requests.append(message)
        payload_type = message["payloadType"]
        message_id = message.get("clientMsgId")

        if self.silent:
            return []
        if payload_type == PROTO_OA_APPLICATION_AUTH_REQ:
            return [text_frame(PROTO_OA_APPLICATION_AUTH_RES, {"payloadType": 2101}, message_id)]
        if payload_type == PROTO_OA_ACCOUNT_AUTH_REQ:
            return [
                text_frame(
                    PROTO_OA_ACCOUNT_AUTH_RES,
                    {"payloadType": 2103, "ctidTraderAccountId": ACCOUNT_ID},
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_GET_TRENDBARS_REQ:
            if self.fail_sends:
                self.fail_sends -= 1
                raise ConnectionError("simulated connection reset")
            if self.error_sequence:
                code = self.error_sequence.pop(0)
                return [
                    text_frame(
                        50,
                        {"payloadType": 50, "errorCode": code, "description": "stub error"},
                        message_id,
                    )
                ]
            replies: list[str] = []
            if self.heartbeat:
                replies.append(text_frame(51, {"payloadType": 51}))
            if self.stale_reply:
                replies.append(
                    text_frame(PROTO_OA_GET_TRENDBARS_RES, {"trendbar": []}, "stale-message-id")
                )
            replies.append(
                text_frame(
                    PROTO_OA_GET_TRENDBARS_RES,
                    {"payloadType": 2138, "symbolId": 1, "period": 9, "trendbar": self.bars},
                    message_id,
                )
            )
            return replies
        raise AssertionError(f"adapter sent an unexpected payload type: {payload_type}")

    def requests_of(self, payload_type: int) -> list[dict]:
        return [item for item in self.requests if item["payloadType"] == payload_type]


def build_transport(server: FakeServer, cfg: Settings | None = None) -> CTraderWebSocketTransport:
    clock = FakeClock()
    return CTraderWebSocketTransport(
        cfg or config(),
        connection_factory=server.connection_factory,
        clock=clock,
        sleep=clock.sleep,
        backoff_base=0.25,
    )


# --- framing ------------------------------------------------------------
def test_websocket_frame_is_plain_json_and_decodes():
    text = encode_websocket_request(PROTO_OA_GET_TRENDBARS_REQ, {"symbolId": 1}, "msg-1")

    assert text.startswith("{")  # WebSocket frames carry their own length
    inbound = decode_message(text.encode("utf-8"))
    assert inbound.payload_type == PROTO_OA_GET_TRENDBARS_REQ
    assert inbound.payload == {"symbolId": 1}
    assert inbound.client_msg_id == "msg-1"


def test_websocket_transport_refuses_order_payload_types():
    with pytest.raises(CTraderProtocolError):
        encode_websocket_request(2106, {"symbolId": 1}, "order-attempt")  # ProtoOANewOrderReq
    for forbidden in (2106, 2108, 2110, 2112):
        assert forbidden not in ALLOWED_REQUEST_TYPES


def test_transport_targets_the_json_websocket_endpoint():
    assert DEFAULT_WEBSOCKET_PORT == 5036
    assert config().ctrader_ws_port == 5036
    assert build_transport(FakeServer()).url == "wss://demo.ctraderapi.com:5036"


# --- transport behaviour ------------------------------------------------
def test_transport_authenticates_then_requests_trendbars():
    end = datetime(2025, 6, 1, tzinfo=timezone.utc)
    server = FakeServer([trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))])
    transport = build_transport(server)

    bars = transport.get_trendbars(2, "H1", limit=42, end=end)

    assert len(bars) == 1
    assert [item["payloadType"] for item in server.requests] == [
        PROTO_OA_APPLICATION_AUTH_REQ,
        PROTO_OA_ACCOUNT_AUTH_REQ,
        PROTO_OA_GET_TRENDBARS_REQ,
    ]
    application_auth = server.requests_of(PROTO_OA_APPLICATION_AUTH_REQ)[0]["payload"]
    assert application_auth == {"clientId": "client-id", "clientSecret": SECRET}

    account_auth = server.requests_of(PROTO_OA_ACCOUNT_AUTH_REQ)[0]["payload"]
    assert account_auth == {"ctidTraderAccountId": ACCOUNT_ID, "accessToken": TOKEN}

    trendbar_request = server.requests_of(PROTO_OA_GET_TRENDBARS_REQ)[0]["payload"]
    assert trendbar_request["symbolId"] == 2
    assert trendbar_request["period"] == 9
    assert trendbar_request["ctidTraderAccountId"] == ACCOUNT_ID
    assert trendbar_request["count"] == 44  # limit + the two padding periods
    assert trendbar_request["toTimestamp"] == int(end.timestamp() * 1000)
    assert trendbar_request["fromTimestamp"] == int(end.timestamp() * 1000) - 44 * 3_600_000
    assert transport.requests_sent == 3
    assert transport.connects == 1


def test_transport_ignores_heartbeats_and_stale_replies():
    bars = [trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))]
    server = FakeServer(bars, heartbeat=True, stale_reply=True)

    assert len(build_transport(server).get_trendbars(1, "H1", limit=3)) == 1


def test_transport_keeps_only_the_requested_number_of_bars():
    stamps = pd.date_range("2025-01-06T07:00:00Z", periods=5, freq="1h")
    server = FakeServer([trendbar(stamp) for stamp in stamps])

    bars = build_transport(server).get_trendbars(1, "H1", limit=2)

    assert len(bars) == 2
    assert bars[-1]["utcTimestampInMinutes"] == int(stamps[-1].timestamp() // 60)


def test_transport_retries_after_connection_reset():
    bars = [trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))]
    server = FakeServer(bars, fail_sends=1)
    transport = build_transport(server)

    assert len(transport.get_trendbars(1, "H1", limit=3)) == 1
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


def test_credentials_never_appear_in_errors():
    server = FakeServer([], error_sequence=["INVALID_REQUEST"])

    with pytest.raises(CTraderAPIError) as excinfo:
        build_transport(server).get_trendbars(1, "H1", limit=3)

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

    for forbidden in ("order", "position", "fund", "deposit", "withdraw", "transfer"):
        assert not any(forbidden in name.lower() for name in public), forbidden


def test_transport_closes_the_socket_when_done():
    server = FakeServer([trendbar(pd.Timestamp("2025-01-06T10:00:00Z"))])
    transport = build_transport(server)

    transport.get_trendbars(1, "H1", limit=3)
    assert len(server.connections) == 1 and not server.connections[0].closed

    transport.close()

    assert server.connections[0].closed is True
    assert transport.connects == 1


# --- provider wiring ----------------------------------------------------
def test_provider_builds_the_websocket_transport_by_default():
    provider = CTraderReadOnlyProvider(config())

    assert isinstance(provider.transport, CTraderWebSocketTransport)
    assert provider.transport.url.endswith(":5036")


def test_provider_can_still_select_the_protobuf_socket_transport():
    provider = CTraderReadOnlyProvider(config(ctrader_transport_kind="socket"))

    assert isinstance(provider.transport, CTraderJSONTransport)


def test_provider_returns_labelled_real_candles_from_the_websocket_transport():
    bars = [
        trendbar(pd.Timestamp("2025-01-06T08:00:00Z"), low=108_400),
        trendbar(pd.Timestamp("2025-01-06T09:00:00Z"), low=108_500),
    ]
    provider = CTraderReadOnlyProvider(config(), transport=build_transport(FakeServer(bars)))

    frame = provider.fetch_candles("EURUSD", "H1", limit=5, end=datetime(2025, 6, 1, tzinfo=timezone.utc))

    assert len(frame) == 2
    assert frame["source"].unique().tolist() == ["ctrader"]
    assert frame["symbol"].unique().tolist() == ["EURUSD"]
    assert frame["timeframe"].unique().tolist() == ["H1"]
    assert frame["low"].iloc[-1] == pytest.approx(1.085)
    assert provider.is_synthetic is False


def test_provider_rejects_symbols_without_a_configured_id():
    provider = CTraderReadOnlyProvider(config(ctrader_symbol_ids="EURUSD=1"), transport=build_transport(FakeServer([])))

    with pytest.raises(CTraderError):
        provider.fetch_candles("GBPUSD", "H1", limit=5)

