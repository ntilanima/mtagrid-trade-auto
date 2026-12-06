"""Tests for the cTrader orders-scope WebSocket session.

The proxy is scripted, so framing, authentication order, the broker symbol
spec, spot subscription, order messages, reconciliation, heartbeats, execution
event attribution, retry policy and error propagation are exercised without
touching the network.  Every payload shape here mirrors the real
``OpenApiMessages.proto`` (``executionType``/``order``/``deal`` at the top
level) so a test can never pass against a schema the broker does not speak.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.broker.ctrader_execution import (
    CTraderExecutionAdapter,
    SimulatedCTraderExecutionBackend,
)
from app.broker.ctrader_execution_transport import (
    ALLOWED_SESSION_TYPES,
    PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ,
    PROTO_OA_RECONCILE_REQ,
    PROTO_OA_SPOT_EVENT,
    PROTO_OA_SYMBOLS_LIST_REQ,
    PROTO_OA_SYMBOL_BY_ID_REQ,
    PROTO_OA_TRADER_REQ,
    CTraderWebSocketExecutionBackend,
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

ACCOUNT_ID = 1234567
SECRET = "super-secret-client-secret"
TOKEN = "super-secret-access-token"

LOT_SIZE = 10_000_000          # cents per lot on an FX symbol
MIN_VOLUME = 100_000           # 0.01 lots
MAX_VOLUME = 500_000_000       # 50 lots
SYMBOLS = {1: "EURUSD", 2: "GBPUSD"}


# --- scripted proxy -----------------------------------------------------
def frame(payload_type: int, payload: dict, message_id: str | None = None) -> str:
    message: dict = {"payloadType": payload_type, "payload": payload}
    if message_id:
        message["clientMsgId"] = message_id
    return json.dumps(message)


class FakeClock:
    def __init__(self, step: float = 0.0) -> None:
        self.now = 100.0
        self.step = step

    def __call__(self) -> float:
        value = self.now
        self.now += self.step
        return value


class FakeConnection:
    """A WebSocket-shaped connection: text frames in, text frames out."""

    def __init__(self, server: "FakeServer") -> None:
        self.server = server
        self.queue: list[str] = []
        self.closed = False
        self.sent: list[dict] = []

    def send(self, text: str) -> None:
        message = json.loads(text)
        self.sent.append(message)
        for reply in self.server.respond(message):
            self.queue.append(reply)

    def recv(self, timeout: float) -> str:
        if not self.queue:
            raise ConnectionError("scripted proxy closed the connection")
        return self.queue.pop(0)

    def close(self) -> None:
        self.closed = True


class FakeServer:
    def __init__(
        self,
        *,
        balance: int = 1_000_000,
        equity: int | None = None,
        positions: list[dict] | None = None,
        orders: list[dict] | None = None,
        unrealized: int | None = None,
        silent_order: bool = False,
        drop_orders: bool = False,
        error_code: str | None = None,
        order_error: str | None = None,
        foreign_event_first: bool = False,
        spot: bool = True,
        fail_connects: int = 0,
        spec: dict | None = None,
    ) -> None:
        self.balance = balance
        self.equity = equity
        self.positions = list(positions or [])
        self.orders = list(orders or [])
        self.unrealized = unrealized
        self.silent_order = silent_order
        self.drop_orders = drop_orders
        self.error_code = error_code
        self.order_error = order_error
        self.foreign_event_first = foreign_event_first
        self.spot = spot
        self.fail_connects = fail_connects
        self.spec = spec or {}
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

    def order_requests(self) -> list[dict]:
        return [r for r in self.requests if r["payloadType"] == NEW_ORDER_REQ]

    def symbol_spec(self, symbol_id: int) -> dict:
        base = {
            "symbolId": symbol_id,
            "digits": 5,
            "pipPosition": 4,
            "minVolume": MIN_VOLUME,
            "maxVolume": MAX_VOLUME,
            "stepVolume": MIN_VOLUME,
            "lotSize": LOT_SIZE,
            "slDistance": 0,
            "tpDistance": 0,
            "distanceSetIn": 1,
            "tradingMode": 0,
        }
        base.update(self.spec)
        return base

    def respond(self, message: dict) -> list[str]:
        self.requests.append(message)
        payload_type = message["payloadType"]
        payload = message["payload"]
        message_id = message.get("clientMsgId")

        if payload_type == 51:  # heartbeat: silent by design
            return []
        if payload_type == 2100:
            return [frame(2101, {}, message_id)]
        if payload_type == 2102:
            return [
                frame(2103, {"ctidTraderAccountId": ACCOUNT_ID}, message_id)
            ]
        if payload_type == PROTO_OA_TRADER_REQ:
            trader = {
                "ctidTraderAccountId": ACCOUNT_ID,
                "balance": self.balance,
                "moneyDigits": 2,
                "depositAssetId": 1,
                "leverageInCents": 10_000,
                "brokerName": "Fake Broker",
                "isLive": False,
            }
            if self.equity is not None:
                trader["equity"] = self.equity
            return [frame(2122, {"trader": trader}, message_id)]
        if payload_type == PROTO_OA_ASSET_LIST_REQ:
            return [
                frame(
                    2113,
                    {"asset": [{"assetId": 1, "name": "USD", "digits": 2}]},
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_SYMBOLS_LIST_REQ:
            return [
                frame(
                    2115,
                    {
                        "symbol": [
                            {"symbolId": sid, "symbolName": name}
                            for sid, name in SYMBOLS.items()
                        ]
                    },
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_SYMBOL_BY_ID_REQ:
            return [
                frame(
                    2117,
                    {
                        "symbol": [
                            self.symbol_spec(int(sid))
                            for sid in payload.get("symbolId", [])
                        ]
                    },
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_RECONCILE_REQ:
            return [
                frame(
                    2125,
                    {"position": list(self.positions), "order": list(self.orders)},
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ:
            rows = []
            if self.unrealized is not None:
                rows = [
                    {
                        "positionId": row.get("positionId"),
                        "netUnrealizedPnL": self.unrealized,
                    }
                    for row in self.positions
                ]
            return [
                frame(
                    2188,
                    {"moneyDigits": 2, "positionUnrealizedPnL": rows},
                    message_id,
                )
            ]
        if payload_type == 2127:
            replies = [frame(2128, {"symbol": [{"symbolId": 1}]}, message_id)]
            if self.spot:
                replies.append(
                    frame(
                        PROTO_OA_SPOT_EVENT,
                        {"symbolId": 1, "bid": 110_000, "ask": 110_010},
                    )
                )
            return replies
        if payload_type == NEW_ORDER_REQ:
            return self._order_reply(payload, message_id)
        if payload_type == AMEND_POSITION_SLTP_REQ:
            return [
                frame(
                    2126,
                    {
                        "ctidTraderAccountId": ACCOUNT_ID,
                        "executionType": "ORDER_REPLACED",
                        "position": {"positionId": payload["positionId"]},
                    },
                )
            ]
        if payload_type == CLOSE_POSITION_REQ:
            return [
                frame(
                    2126,
                    {
                        "ctidTraderAccountId": ACCOUNT_ID,
                        "executionType": "ORDER_FILLED",
                        "position": {"positionId": payload["positionId"]},
                        "order": {"orderId": 9100, "executedVolume": 1_000_000},
                        "deal": {"executionPrice": 1.1010},
                    },
                )
            ]
        if payload_type == CANCEL_ORDER_REQ:
            return [
                frame(
                    2126,
                    {
                        "ctidTraderAccountId": ACCOUNT_ID,
                        "executionType": "ORDER_CANCELLED",
                        "order": {"orderId": payload["orderId"]},
                    },
                )
            ]
        raise AssertionError(f"unexpected payload type {payload_type}")

    def _order_reply(self, payload: dict, message_id: str | None) -> list[str]:
        if self.drop_orders:
            raise ConnectionError("scripted proxy dropped the order frame")
        if self.silent_order:
            return [frame(51, {}) for _ in range(40)]
        if self.error_code:
            return [
                frame(
                    50,
                    {"errorCode": self.error_code, "description": "rejected"},
                    message_id,
                )
            ]
        if self.order_error:
            return [
                frame(
                    2132,
                    {
                        "errorCode": self.order_error,
                        "description": "broker refused the order",
                        "order": {"clientOrderId": payload["clientOrderId"]},
                    },
                )
            ]

        client_order_id = payload["clientOrderId"]
        volume = payload["volume"]
        self.positions.append(
            {
                "positionId": 9001,
                "tradeData": {
                    "symbolId": payload["symbolId"],
                    "volume": volume,
                    "tradeSide": payload["tradeSide"],
                    "label": client_order_id,
                    "comment": payload.get("comment", ""),
                },
                "price": 1.1001,
                "stopLoss": 1.0950,
                "takeProfit": 1.1090,
            }
        )

        replies: list[str] = []
        if self.foreign_event_first:
            # A stop on another position filling while this order is in flight.
            replies.append(
                frame(
                    2126,
                    {
                        "ctidTraderAccountId": ACCOUNT_ID,
                        "executionType": "ORDER_FILLED",
                        "order": {
                            "orderId": 4242,
                            "clientOrderId": "someone-else",
                            "executedVolume": 100_000,
                        },
                        "deal": {"executionPrice": 1.2},
                    },
                )
            )
        replies.append(
            frame(
                2126,
                {
                    "ctidTraderAccountId": ACCOUNT_ID,
                    "executionType": "ORDER_ACCEPTED",
                    "position": {"positionId": 9001},
                    "order": {
                        "orderId": 9001,
                        "clientOrderId": client_order_id,
                        "orderType": "MARKET",
                        "executedVolume": 0,
                    },
                },
            )
        )
        replies.append(
            frame(
                2126,
                {
                    "ctidTraderAccountId": ACCOUNT_ID,
                    "executionType": "ORDER_FILLED",
                    "position": {
                        "positionId": 9001,
                        "tradeData": {
                            "symbolId": payload["symbolId"],
                            "volume": volume,
                            "tradeSide": payload["tradeSide"],
                            "label": client_order_id,
                        },
                        "price": 1.1001,
                        "stopLoss": 1.0950,
                        "takeProfit": 1.1090,
                    },
                    "order": {
                        "orderId": 9001,
                        "clientOrderId": client_order_id,
                        "executedVolume": volume,
                    },
                    "deal": {"executionPrice": 1.1001},
                },
            )
        )
        return replies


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
        ctrader_heartbeat_seconds=2,
        execution_layer_enabled=True,
        execution_environment="demo",
        broker_routing="ctrader_only",
    )
    values.update(overrides)
    return Settings(**values)


def session(
    server: FakeServer, clock: FakeClock | None = None, **overrides
) -> CTraderWebSocketExecutionBackend:
    return CTraderWebSocketExecutionBackend(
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
        "volume": 1_000_000,
        "relativeStopLoss": 5000,
        "relativeTakeProfit": 9000,
        "clientOrderId": "sg-socket-1",
        "label": "sg-socket-1",
        "comment": "autotrader",
        "timeInForce": "IMMEDIATE_OR_CANCEL",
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


def open_position(volume: int = MIN_VOLUME) -> dict:
    return {
        "positionId": 9001,
        "tradeData": {
            "symbolId": 1,
            "volume": volume,
            "tradeSide": "BUY",
            "label": "sg-socket-1",
        },
        "price": 1.1001,
        "stopLoss": 1.0950,
        "takeProfit": 1.1090,
        "usedMargin": 33_33,
        "moneyDigits": 2,
    }


# --- authentication, account and specs ---------------------------------
def test_the_session_authenticates_before_it_orders():
    server = FakeServer()
    connection = session(server)

    connection.connect()
    connection.send_new_order({"payloadType": NEW_ORDER_REQ, "payload": order_payload()})

    assert server.payload_types()[:2] == [2100, 2102]
    assert NEW_ORDER_REQ in server.payload_types()


def test_connect_reads_the_spec_and_reconciles_before_it_is_usable():
    server = FakeServer()
    connection = session(server)
    connection.connect()

    types = server.payload_types()
    assert PROTO_OA_SYMBOLS_LIST_REQ in types
    assert PROTO_OA_SYMBOL_BY_ID_REQ in types
    assert PROTO_OA_RECONCILE_REQ in types


def test_the_account_balance_is_read_from_the_trader_response():
    connection = session(FakeServer(balance=1_000_000))
    account = connection.connect()

    assert account["balance"] == pytest.approx(10_000.0)
    assert account["equity"] == pytest.approx(10_000.0)
    assert account["equity_source"] == "balance (no open positions)"
    assert account["isLive"] is False
    assert account["currency"] == "USD"


def test_equity_comes_from_the_brokers_unrealised_pnl_when_a_position_is_open():
    server = FakeServer(
        balance=1_000_000,
        positions=[open_position()],
        unrealized=-2_50,  # -2.50 in moneyDigits=2
    )
    connection = session(server)
    account = connection.connect()

    assert account["balance"] == pytest.approx(10_000.0)
    assert account["equity"] == pytest.approx(9_997.5)
    assert account["equity_source"] == "balance+netUnrealizedPnL"
    assert account["margin"] == pytest.approx(33.33)
    assert account["marginFree"] == pytest.approx(9_997.5 - 33.33)
    assert PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ in server.payload_types()


def test_the_symbol_spec_comes_from_the_broker_not_the_configuration():
    server = FakeServer(spec={"slDistance": 30, "minVolume": 200_000})
    connection = session(server)
    connection.connect()

    records = {record["symbolId"]: record for record in connection.symbols()}
    eurusd = records[1]
    assert eurusd["symbolName"] == "EURUSD"
    assert eurusd["lotSize"] == LOT_SIZE
    assert eurusd["minVolume"] == 200_000
    assert eurusd["slDistance"] == 30
    assert eurusd["digits"] == 5


def test_a_broker_symbol_outside_the_instrument_table_is_skipped_not_fatal():
    """A cTrader broker lists stocks and CFDs beside FX.

    The per-account overlay used to carry every listed symbol, and ``symbols()``
    called ``get_instrument`` on each one — so the first foreign ticker raised
    ``ValueError: Unsupported symbol '1.XHKG'`` and no cTrader engine could pass
    startup. The unknown id is skipped; the FX records are still returned.
    """

    server = FakeServer()
    connection = session(server, ctrader_symbol_ids="EURUSD=1,GBPUSD=2,1.XHKG=99")
    connection.connect()

    symbols = {record["symbolName"] for record in connection.symbols()}
    assert symbols == {"EURUSD", "GBPUSD"}


def test_a_spot_subscription_prices_the_quote():
    server = FakeServer()
    connection = session(server)
    connection.connect()

    quote = connection.quote(1)
    assert quote["bid"] == pytest.approx(1.1)
    assert quote["ask"] == pytest.approx(1.1001)
    assert 2127 in server.payload_types()


# --- order messages ----------------------------------------------------
def test_a_market_order_is_filled_and_its_stop_is_sent_as_a_relative_distance():
    server = FakeServer()
    connection = session(server)
    connection.connect()

    event = connection.send_new_order(
        {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
    )
    assert event["executionType"] == "ORDER_ACCEPTED"

    sent = server.order_requests()[0]["payload"]
    # cTrader validates volume against the symbol's own lotSize, so a 0.10 lot
    # order is 1,000,000 volume units, not 10.
    assert sent["volume"] == 1_000_000
    # Absolute stops are unsupported on MARKET orders; the bracket travels as
    # relative distances in 1/100,000 of a price.
    assert "stopLoss" not in sent
    assert "takeProfit" not in sent
    assert sent["relativeStopLoss"] == 5000
    assert sent["relativeTakeProfit"] == 9000
    assert sent["timeInForce"] == "IMMEDIATE_OR_CANCEL"
    assert sent["clientOrderId"] == "sg-socket-1"
    assert sent["label"] == "sg-socket-1"


def test_a_foreign_execution_event_is_not_mistaken_for_the_reply():
    server = FakeServer(foreign_event_first=True)
    connection = session(server)
    connection.connect()

    event = connection.send_new_order(
        {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
    )
    # Attribution is by clientOrderId, so the other position's fill is skipped.
    assert event["order"]["clientOrderId"] == "sg-socket-1"
    assert len(connection.buffered_events()) >= 2


def test_an_asynchronous_order_error_is_a_rejection():
    server = FakeServer(order_error="TRADING_BAD_VOLUME")
    connection = session(server)
    connection.connect()

    with pytest.raises(BrokerRejected) as error:
        connection.send_new_order(
            {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
        )
    assert error.value.code == "TRADING_BAD_VOLUME"
    assert connection.order_errors()


def test_positions_and_pending_come_from_reconcile():
    server = FakeServer(
        positions=[open_position()],
        orders=[
            {
                "orderId": 7001,
                "tradeData": {
                    "symbolId": 2,
                    "volume": 200_000,
                    "tradeSide": "SELL",
                },
                "orderType": "LIMIT",
                "limitPrice": 1.1,
                "stopLoss": 1.11,
                "clientOrderId": "sg-limit-1",
            }
        ],
    )
    connection = session(server)
    connection.connect()

    positions = connection.positions()
    assert len(positions) == 1
    assert positions[0]["volume"] == MIN_VOLUME
    assert positions[0]["tradeSide"] == "BUY"
    assert positions[0]["price"] == pytest.approx(1.1001)
    assert positions[0]["stopLoss"] == pytest.approx(1.095)
    # Broker-side identification uses the label we send, not a field the broker
    # never puts on a position.
    assert positions[0]["clientOrderId"] == "sg-socket-1"

    orders = connection.orders()
    assert len(orders) == 1
    assert orders[0]["orderType"] == "LIMIT"
    assert orders[0]["volume"] == 200_000
    assert orders[0]["clientOrderId"] == "sg-limit-1"


def test_amend_close_and_cancel_use_the_order_messages():
    server = FakeServer()
    connection = session(server)
    connection.connect()

    amended = connection.amend_stop_take_profit(
        {"payload": {"positionId": 9001, "stopLoss": 1.0990}}
    )
    assert amended["executionType"] == "ORDER_REPLACED"

    closed = connection.close_position({"payload": {"positionId": 9001, "volume": 1_000_000}})
    assert closed["executionType"] == "ORDER_FILLED"

    cancelled = connection.cancel_order({"payload": {"orderId": 7001}})
    assert cancelled["executionType"] == "ORDER_CANCELLED"

    assert {AMEND_POSITION_SLTP_REQ, CLOSE_POSITION_REQ, CANCEL_ORDER_REQ} <= set(
        server.payload_types()
    )


# --- refusals and failure policy ---------------------------------------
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
    # The read half of the orders session needs the broker's own specs and P&L.
    assert PROTO_OA_SYMBOLS_LIST_REQ in ALLOWED_SESSION_TYPES
    assert PROTO_OA_SYMBOL_BY_ID_REQ in ALLOWED_SESSION_TYPES
    assert PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ in ALLOWED_SESSION_TYPES
    # Funding never is.
    for forbidden in (2114 + 12, 2143, 2144):
        assert forbidden not in ALLOWED_SESSION_TYPES

    with pytest.raises(BrokerRejected):
        encode_execution_frame(PROTO_OA_GET_TRENDBARS_REQ, {}, "m-1")


def test_live_accounts_are_refused():
    live = config()
    live.ctrader_is_demo = False
    with pytest.raises(LiveTradingRefused):
        CTraderWebSocketExecutionBackend(live)


def test_missing_symbol_ids_are_refused_rather_than_guessed():
    with pytest.raises(BrokerNotConfigured):
        CTraderWebSocketExecutionBackend(config(ctrader_symbol_ids=""))


def test_the_session_uses_the_websocket_port_not_the_protobuf_one():
    # JSON frames on 5035 are rejected by the proxy; this is the bug that made
    # the orders path unable to authenticate at all.
    backend = CTraderWebSocketExecutionBackend(config(ctrader_ws_port=5036))
    assert backend._port == 5036


def test_a_non_retryable_api_error_keeps_its_code():
    server = FakeServer(error_code="ORDER_REJECTED")
    connection = session(server)
    connection.connect()

    with pytest.raises(BrokerRejected) as error:
        connection.send_new_order(
            {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
        )
    assert error.value.code == "ORDER_REJECTED"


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
    assert len(server.order_requests()) == 1


def test_a_dropped_connection_is_not_retried_for_an_order():
    server = FakeServer(drop_orders=True)
    connection = session(server)
    connection.connect()

    with pytest.raises(BrokerConnectionError):
        connection.send_new_order(
            {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
        )
    assert len(server.order_requests()) == 1


def test_an_idle_session_sends_heartbeats():
    # Spotware drops a silent connection, so the session must keep sending
    # ProtoHeartbeatEvent (payload type 51).
    server = FakeServer(positions=[open_position()], unrealized=0)
    connection = session(server, clock=FakeClock(5.0))
    connection.connect()
    connection.quote(1)

    assert 51 in server.payload_types()
    assert connection.heartbeats_sent >= 1


# --- adapter and engine ------------------------------------------------
def test_the_adapter_uses_the_websocket_session_when_simulation_is_off():
    adapter = CTraderExecutionAdapter(config())
    assert isinstance(adapter.backend_for_tests(), CTraderWebSocketExecutionBackend)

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


def test_the_adapters_volume_bounds_come_from_the_broker_spec():
    adapter = CTraderExecutionAdapter(
        config(), backend=session(FakeServer())
    )
    adapter.connect()

    spec = adapter.instrument("EURUSD")
    # minVolume 100_000 / lotSize 10_000_000 = 0.01 lots
    assert spec.volume_min == pytest.approx(0.01)
    assert spec.volume_max == pytest.approx(50.0)
    assert spec.volume_step == pytest.approx(0.01)
    assert spec.min_stop_distance == pytest.approx(0.0)
    assert spec.trade_mode == "full"


def test_a_minimum_stop_distance_is_applied_from_the_broker_spec():
    adapter = CTraderExecutionAdapter(
        config(), backend=session(FakeServer(spec={"slDistance": 30}))
    )
    adapter.connect()

    # 30 points on a 5-digit symbol is a price distance of 0.00030.
    assert adapter.instrument("EURUSD").min_stop_distance == pytest.approx(0.0003)


def test_the_engine_trades_on_the_websocket_session():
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
    # cTrader answers a market order with ORDER_ACCEPTED first; the fill follows
    # as a separate event and is picked up by reconciliation, so the reply's
    # filled volume is honestly zero until the broker reports the deal.
    assert report.results[0].status.value == "submitted"

    sent = server.order_requests()[0]["payload"]
    # The wire volume is lots x the broker's lotSize, never lots x 100.
    assert sent["volume"] % MIN_VOLUME == 0
    assert sent["volume"] > MIN_VOLUME
    assert sent["relativeStopLoss"] == 450

    positions = engine.positions()
    assert len(positions) == 1
    assert positions[0].protected is True
    assert positions[0].volume == pytest.approx(0.1)
    assert positions[0].symbol == "EURUSD"

    reconciliation = engine.reconcile("ctrader")
    assert reconciliation.clean is True


def test_no_credential_reaches_an_order_frame_or_an_error():
    server = FakeServer()
    connection = session(server)
    connection.connect()
    connection.send_new_order(
        {"payloadType": NEW_ORDER_REQ, "payload": order_payload()}
    )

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


def test_a_disconnected_adapter_explains_itself():
    """Broker Connections renders ``detail`` when an adapter reports one.

    MT5 overrides ``health()`` and always explained itself; cTrader inherited the base
    version, so the page showed "DISCONNECTED" beside a card with a full explanation and no
    reason for the asymmetry. The base implementation now says why it is disconnected —
    asserted here on the real cTrader adapter, which is the one that inherited it.
    """

    adapter = CTraderExecutionAdapter(config())
    health = adapter.health()

    assert health["state"] == "disconnected"
    assert health["connected"] is False
    assert "no execution session is open" in health["detail"]


def test_a_connected_adapter_does_not_claim_more_than_a_session():
    adapter = CTraderExecutionAdapter(config(), backend=session(FakeServer()))
    adapter.connect()

    health = adapter.health()

    assert health["state"] == "connected"
    assert health["detail"] == "this adapter holds an execution session"
