"""Tests for the cTrader orders-scope socket session.

The socket is scripted, so the framing, authentication order, spot
subscription, order messages, reconciliation, retry policy and error
propagation are exercised without touching the network.  A failed order is
never resent, and no credentials appear in any error.
"""

from __future__ import annotations

import json

import pytest

from app.broker.ctrader_execution import (
    CTraderExecutionAdapter,
    SimulatedCTraderExecutionBackend,
)
from app.broker.ctrader_execution_transport import (
    ALLOWED_SESSION_TYPES,
    PROTO_OA_RECONCILE_REQ,
    PROTO_OA_SPOT_EVENT,
    PROTO_OA_TRADER_REQ,
    CTraderSocketExecutionBackend,
    encode_execution_frame,
)
from app.broker.ctrader_orders import (
    AMEND_POSITION_SLTP_REQ,
    CANCEL_ORDER_REQ,
    CLOSE_POSITION_REQ,
    CTRADER_EXECUTION_REQUEST_TYPES,
    NEW_ORDER_REQ,
)
from app.broker.ctrader_protocol import (
    PROTO_OA_ASSET_LIST_REQ,
    PROTO_OA_GET_TRENDBARS_REQ,
    RateLimiter,
)
from app.broker.errors import (
    BrokerConnectionError,
    BrokerNotConfigured,
    BrokerRejected,
    BrokerTimeout,
    LiveTradingRefused,
)
from app.broker.models import Environment
from app.config import Settings
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.engine import ExecutionEngine
from app.execution.state import InMemoryExecutionStore
from app.strategies.base import TradeSignal
from datetime import datetime, timezone

ACCOUNT_ID = 1234567
SECRET = "super-secret-client-secret"
TOKEN = "super-secret-access-token"


# --- scripted proxy -----------------------------------------------------
def frame(
    payload_type: int, payload: dict, message_id: str | None = None
) -> bytes:
    body = json.dumps(
        {
            "clientMsgId": message_id,
            "payloadType": payload_type,
            "payload": payload,
        }
    ).encode("utf-8")
    return len(body).to_bytes(4, "big") + body


class FakeClock:
    def __init__(self, step: float = 0.0) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        value = self.now
        self.now += self.step
        return value


class FakeConnection:
    def __init__(self, server: "FakeServer") -> None:
        self.server = server
        self.buffer = b""
        self.closed = False
        self.sent: list[dict] = []

    def send(self, data: bytes) -> None:
        length = int.from_bytes(data[:4], "big")
        assert length == len(data) - 4, "frame length prefix is wrong"
        message = json.loads(data[4:].decode("utf-8"))
        self.sent.append(message)
        self.buffer += self.server.respond(message)

    def recv_exact(self, size: int) -> bytes:
        if len(self.buffer) < size:
            raise ConnectionError("scripted proxy closed the connection")
        chunk, self.buffer = self.buffer[:size], self.buffer[size:]
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeServer:
    def __init__(
        self,
        *,
        balance: int = 1_000_000,
        positions: list[dict] | None = None,
        orders: list[dict] | None = None,
        silent_order: bool = False,
        drop_orders: bool = False,
        error_code: str | None = None,
        spot: bool = True,
        fail_connects: int = 0,
    ) -> None:
        self.balance = balance
        self.positions = list(positions or [])
        self.orders = list(orders or [])
        self.silent_order = silent_order
        self.drop_orders = drop_orders
        self.error_code = error_code
        self.spot = spot
        self.fail_connects = fail_connects
        self.requests: list[dict] = []
        self.connections: list[FakeConnection] = []

    def connection_factory(self) -> FakeConnection:
        if self.fail_connects:
            self.fail_connects -= 1
            raise ConnectionError("the proxy refused the connection")
        connection = FakeConnection(self)
        self.connections.append(connection)
        return connection

    def payload_types(self) -> list[int]:
        return [request["payloadType"] for request in self.requests]

    def respond(self, message: dict) -> bytes:
        self.requests.append(message)
        payload_type = message["payloadType"]
        payload = message["payload"]

        if payload_type == 2100:
            return frame(2101, {})
        if payload_type == 2102:
            return frame(2103, {"ctidTraderAccountId": ACCOUNT_ID, "isLive": False})
        if payload_type == PROTO_OA_TRADER_REQ:
            return frame(
                2122,
                {
                    "trader": {
                        "ctidTraderAccountId": ACCOUNT_ID,
                        "balance": self.balance,
                        "equity": self.balance,
                        "moneyDigits": 2,
                        "depositAssetId": 1,
                        "leverageInCents": 10_000,
                        "brokerName": "Fake Broker",
                    }
                },
            )
        if payload_type == PROTO_OA_ASSET_LIST_REQ:
            return frame(
                2113,
                {
                    "asset": [
                        {"assetId": 1, "name": "USD", "displayName": "US Dollar", "digits": 2}
                    ]
                },
            )
        if payload_type == PROTO_OA_RECONCILE_REQ:
            return frame(
                2125,
                {"position": list(self.positions), "order": list(self.orders)},
            )
        if payload_type == 2127:
            body = frame(2128, {"symbol": [{"symbolId": 1}]})
            if self.spot:
                body += frame(
                    PROTO_OA_SPOT_EVENT,
                    {"symbolId": 1, "bid": 110_000, "ask": 110_010},
                )
            return body
        if payload_type == NEW_ORDER_REQ:
            if self.drop_orders:
                return b""
            if self.silent_order:
                return b"".join(frame(51, {}) for _ in range(60))
            if self.error_code:
                return frame(
                    50,
                    {"errorCode": self.error_code, "description": "rejected"},
                )
            volume = payload["volume"]
            self.positions.append(
                {
                    "positionId": 9001,
                    "tradeData": {
                        "symbolId": payload["symbolId"],
                        "volume": volume,
                        "tradeSide": payload["tradeSide"],
                    },
                    "price": 110_010,
                    "stopLoss": payload["stopLoss"],
                    "takeProfit": payload.get("takeProfit"),
                    "clientOrderId": payload.get("clientOrderId", ""),
                }
            )
            return frame(
                2126,
                {
                    "executionReport": {
                        "executionType": "ORDER_FILLED",
                        "orderId": 9001,
                        "positionId": 9001,
                        "volume": volume,
                        "executionPrice": 1.1001,
                        "order": {
                            "tradeSide": payload["tradeSide"],
                            "volume": volume,
                            "stopLoss": payload["stopLoss"],
                            "takeProfit": payload.get("takeProfit"),
                            "clientOrderId": payload.get("clientOrderId", ""),
                        },
                    }
                },
            )
        if payload_type == AMEND_POSITION_SLTP_REQ:
            return frame(
                2126,
                {
                    "executionReport": {
                        "executionType": "ORDER_REPLACED",
                        "positionId": payload["positionId"],
                        "volume": 10,
                        "executionPrice": 1.1005,
                    }
                },
            )
        if payload_type == CLOSE_POSITION_REQ:
            return frame(
                2126,
                {
                    "executionReport": {
                        "executionType": "ORDER_FILLED",
                        "positionId": payload["positionId"],
                        "volume": payload.get("volume", 10),
                        "executionPrice": 1.1010,
                    }
                },
            )
        if payload_type == CANCEL_ORDER_REQ:
            return frame(
                2126,
                {
                    "executionReport": {
                        "executionType": "ORDER_CANCELLED",
                        "orderId": payload["orderId"],
                    }
                },
            )
        raise AssertionError(f"unexpected payload type {payload_type}")


# --- helpers ------------------------------------------------------------
def config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        daily_loss_limit_pct=1.0,
        max_daily_trades=10,
        max_open_positions=3,
        max_open_risk_pct=2.0,
        min_reward_risk=1.5,
        max_spread_pips=2.0,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_client_id="client-id",
        ctrader_client_secret=SECRET,
        ctrader_access_token=TOKEN,
        ctrader_account_id=str(ACCOUNT_ID),
        ctrader_symbol_ids="EURUSD=1,GBPUSD=2",
        ctrader_execution_enabled=True,
        ctrader_execution_simulated=False,
        ctrader_timeout_seconds=5,
        ctrader_max_retries=2,
        ctrader_rate_limit_per_second=50,
        execution_layer_enabled=True,
        execution_environment="demo",
        broker_routing="ctrader_only",
    )
    values.update(overrides)
    return Settings(**values)


def session(
    server: FakeServer, clock: FakeClock | None = None, **overrides
) -> CTraderSocketExecutionBackend:
    return CTraderSocketExecutionBackend(
        config(**overrides),
        connection_factory=server.connection_factory,
        limiter=RateLimiter(50.0, clock=lambda: 0.0, sleep=lambda _: None),
        clock=clock or FakeClock(),
        sleep=lambda _: None,
    )


def order_payload(**overrides) -> dict:
    payload = {
        "ctidTraderAccountId": ACCOUNT_ID,
        "symbolId": 1,
        "orderType": "MARKET",
        "tradeSide": "BUY",
        "volume": 10,
        "stopLoss": 1.0950,
        "takeProfit": 1.1090,
        "clientOrderId": "sg-socket-1",
        "comment": "autotrader",
        "timeInForce": "GTC",
    }
    payload.update(overrides)
    return payload


def make_signal() -> TradeSignal:
    entry = 1.10000
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=datetime(2025, 6, 2, 10, tzinfo=timezone.utc),
        entry_price=entry,
        stop_price=entry - 0.0045,
        target_price=entry + 0.0090,
        atr=0.0030,
        rsi=55.0,
        adx=28.0,
        reasons=("unit-test",),
    )


# --- authentication and pricing ----------------------------------------
def test_the_session_authenticates_before_it_orders():
    server = FakeServer()
    connection = session(server)

    connection.connect()
    connection.send_new_order({"payloadType": NEW_ORDER_REQ, "payload": order_payload()})

    assert server.payload_types()[:2] == [2100, 2102]
    assert NEW_ORDER_REQ in server.payload_types()


def test_the_account_balance_is_read_from_the_trader_response():
    connection = session(FakeServer(balance=1_000_000))
    account = connection.connect()

    assert account["balance"] == pytest.approx(10_000.0)
    assert account["equity"] == pytest.approx(10_000.0)
    assert account["isLive"] is False
    assert account["currency"] == "USD"


def test_a_spot_subscription_prices_the_quote():
    server = FakeServer()
    connection = session(server)
    connection.connect()

    quote = connection.quote(1)
    assert quote["bid"] == pytest.approx(1.1)
    assert quote["ask"] == pytest.approx(1.1001)
    assert 2127 in server.payload_types()


def test_a_market_order_is_filled_and_its_stop_is_sent():
    server = FakeServer()
    connection = session(server)
    connection.connect()

    event = connection.send_new_order(
        {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
    )
    assert event["executionReport"]["executionType"] == "ORDER_FILLED"

    sent = [
        request["payload"]
        for request in server.requests
        if request["payloadType"] == NEW_ORDER_REQ
    ][0]
    assert sent["volume"] == 10
    assert sent["stopLoss"] == pytest.approx(1.0950)
    assert sent["clientOrderId"] == "sg-socket-1"


def test_positions_and_pending_come_from_reconcile():
    server = FakeServer(
        positions=[
            {
                "positionId": 9001,
                "tradeData": {"symbolId": 1, "volume": 10, "tradeSide": "BUY"},
                "price": 110_000,
                "stopLoss": 109_500,
                "takeProfit": 110_900,
            }
        ],
        orders=[
            {
                "orderId": 7001,
                "tradeData": {"symbolId": 2, "volume": 20, "tradeSide": "SELL"},
                "orderType": "LIMIT",
                "limitPrice": 110_000,
                "stopLoss": 111_000,
            }
        ],
    )
    connection = session(server)
    connection.connect()

    positions = connection.positions()
    assert len(positions) == 1
    assert positions[0]["volume"] == 10
    assert positions[0]["tradeSide"] == "BUY"
    assert positions[0]["price"] == pytest.approx(1.1)
    assert positions[0]["stopLoss"] == pytest.approx(1.095)

    orders = connection.orders()
    assert len(orders) == 1
    assert orders[0]["orderType"] == "LIMIT"
    assert orders[0]["volume"] == 20


def test_amend_close_and_cancel_use_the_order_messages():
    server = FakeServer()
    connection = session(server)
    connection.connect()

    amended = connection.amend_stop_take_profit(
        {"payload": {"positionId": 9001, "stopLoss": 1.0990}}
    )
    assert amended["executionReport"]["executionType"] == "ORDER_REPLACED"

    closed = connection.close_position({"payload": {"positionId": 9001, "volume": 5}})
    assert closed["executionReport"]["executionType"] == "ORDER_FILLED"

    cancelled = connection.cancel_order({"payload": {"orderId": 7001}})
    assert cancelled["executionReport"]["executionType"] == "ORDER_CANCELLED"

    assert {AMEND_POSITION_SLTP_REQ, CLOSE_POSITION_REQ, CANCEL_ORDER_REQ} <= set(
        server.payload_types()
    )


# --- refusals -----------------------------------------------------------
def test_a_refused_payload_type_never_leaves_the_client():
    server = FakeServer()
    connection = session(server)

    with pytest.raises(BrokerRejected) as error:
        connection.send_new_order(
            {"payloadType": PROTO_OA_GET_TRENDBARS_REQ, "payload": {}}
        )
    assert error.value.code == "PAYLOAD_TYPE_NOT_ALLOWED"
    assert server.requests == []


def test_the_session_allow_list_is_separate_from_market_data():
    assert PROTO_OA_GET_TRENDBARS_REQ not in ALLOWED_SESSION_TYPES
    assert CTRADER_EXECUTION_REQUEST_TYPES <= ALLOWED_SESSION_TYPES
    assert 2100 in ALLOWED_SESSION_TYPES

    with pytest.raises(BrokerRejected):
        encode_execution_frame(PROTO_OA_GET_TRENDBARS_REQ, {}, "m-1")


def test_live_accounts_are_refused():
    # Two independent layers refuse a live cTrader account.  The configuration
    # layer refuses it outright (see tests/test_security.py); this test proves
    # the backend refuses too, so neither layer is load-bearing on its own.
    live = config()
    live.ctrader_is_demo = False
    with pytest.raises(LiveTradingRefused):
        CTraderSocketExecutionBackend(live)


def test_missing_symbol_ids_are_refused_rather_than_guessed():
    with pytest.raises(BrokerNotConfigured):
        CTraderSocketExecutionBackend(config(ctrader_symbol_ids=""))


def test_a_non_retryable_api_error_keeps_its_code():
    server = FakeServer(error_code="ORDER_REJECTED")
    connection = session(server)
    connection.connect()

    with pytest.raises(BrokerRejected) as error:
        connection.send_new_order(
            {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
        )
    assert error.value.code == "ORDER_REJECTED"


# --- failure policy ----------------------------------------------------
def test_connect_is_retried_before_anything_is_sent():
    server = FakeServer(fail_connects=1)
    connection = session(server)

    account = connection.connect()
    assert account["balance"] == pytest.approx(10_000.0)
    assert connection.connects == 1
    assert len(server.connections) == 1


def test_an_ambiguous_order_failure_is_not_resent():
    server = FakeServer(silent_order=True)
    connection = session(server, clock=FakeClock(1.0))
    connection.connect()

    with pytest.raises(BrokerTimeout):
        connection.send_new_order(
            {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
        )

    order_requests = [
        request for request in server.requests if request["payloadType"] == NEW_ORDER_REQ
    ]
    assert len(order_requests) == 1


def test_a_dropped_connection_is_not_retried_for_an_order():
    server = FakeServer(drop_orders=True)
    connection = session(server)
    connection.connect()

    with pytest.raises(BrokerConnectionError):
        connection.send_new_order(
            {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
        )

    order_requests = [
        request
        for request in server.requests
        if request["payloadType"] == NEW_ORDER_REQ
    ]
    assert len(order_requests) == 1


# --- adapter and engine ------------------------------------------------
def test_the_adapter_uses_the_socket_session_when_simulation_is_off():
    adapter = CTraderExecutionAdapter(config())
    assert isinstance(adapter.backend_for_tests(), CTraderSocketExecutionBackend)

    simulated = CTraderExecutionAdapter(config(ctrader_execution_simulated=True))
    assert isinstance(
        simulated.backend_for_tests(), SimulatedCTraderExecutionBackend
    )


def test_the_adapter_reports_the_demo_environment():
    adapter = CTraderExecutionAdapter(
        config(), backend=session(FakeServer())
    )
    info = adapter.connect()
    assert info.environment is Environment.DEMO
    assert info.is_demo is True
    assert info.masked_account.startswith("****")


def test_the_engine_trades_on_the_socket_session():
    server = FakeServer()
    cfg = config()
    adapter = CTraderExecutionAdapter(cfg, backend=session(server))
    engine = ExecutionEngine(
        {"ctrader": adapter},
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(cfg),
        config=cfg,
    )
    adapter.connect()

    report = engine.submit(make_signal())
    assert report.accepted is True
    assert report.results[0].broker == "ctrader"
    assert report.results[0].filled_volume == pytest.approx(0.1)

    positions = engine.positions()
    assert len(positions) == 1
    assert positions[0].protected is True
    assert positions[0].volume == pytest.approx(0.1)
    assert positions[0].symbol == "EURUSD"

    reconciliation = engine.reconcile("ctrader")
    assert reconciliation.clean is True
    assert reconciliation.matched == (positions[0].position_id,)


def test_no_credential_reaches_an_order_frame_or_an_error():
    server = FakeServer()
    connection = session(server)
    connection.connect()
    connection.send_new_order(
        {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
    )

    # Credentials belong in the two authentication frames only; no order or
    # account frame may carry them.
    other_frames = [
        request
        for request in server.requests
        if request["payloadType"] not in (2100, 2102)
    ]
    text = json.dumps(other_frames)
    assert SECRET not in text
    assert TOKEN not in text

    with pytest.raises(BrokerRejected) as error:
        connection.send_new_order(
            {"payloadType": PROTO_OA_GET_TRENDBARS_REQ, "payload": {}}
        )
    assert SECRET not in str(error.value)
    assert TOKEN not in str(error.value)
