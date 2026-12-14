"""The per-account MT5 adapter: models, sizing inputs and order mapping."""

from __future__ import annotations

import pytest

from app.broker.errors import BrokerRejected, LiveTradingRefused
from app.broker.models import OrderRequest, OrderSide, OrderStatus, OrderType
from app.broker.mt5_account import MT5AccountAdapter, mt5_execution_readiness
from app.config import Settings

ACCOUNT_ID = "11111111-2222-3333-4444-555555555555"
CREDS = {
    "login": "1234567",
    "password": "demo-password-value",
    "server": "EGM Securities-Demo",
}


def settings(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        mt5_bridge_url="http://gateway.local:8765",
        mt5_bridge_token="token-value-1234567890",
        mt5_symbol_suffix=".r",
        min_lot_size=0.01,
        lot_step=0.01,
        max_lot_size=5.0,
    )
    values.update(overrides)
    return Settings(**values)


def account(**overrides) -> dict:
    values = {
        "id": ACCOUNT_ID,
        "name": "EGM demo",
        "broker": "mt5",
        "environment": "demo",
        "execution_mode": "demo",
        "symbols": ["EURUSD", "GBPUSD"],
    }
    values.update(overrides)
    return values


class FakeClient:
    base_url = "http://gateway.local:8765"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.is_demo = True
        self.retcode = 10009
        self.fail: Exception | None = None

    def _record(self, name: str, **kwargs) -> None:
        self.calls.append((name, kwargs))
        if self.fail is not None:
            raise self.fail

    def start_session(self, account_id, **kwargs):
        self._record("start_session", account_id=account_id, **kwargs)
        return {"account_id": account_id, "state": "RUNNING"}

    def stop_session(self, account_id):
        self._record("stop_session", account_id=account_id)
        return {"stopped": True}

    def account(self, account_id):
        self._record("account", account_id=account_id)
        return {
            "login": 1234567,
            "balance": 5000.0,
            "equity": 5010.0,
            "margin": 100.0,
            "margin_free": 4910.0,
            "leverage": 100.0,
            "currency": "USD",
            "server": "EGM Securities-Demo",
            "is_demo": self.is_demo,
        }

    def symbols(self, account_id):
        self._record("symbols", account_id=account_id)
        return [
            {
                "name": "EURUSD.r",
                "digits": 5,
                "point": 0.00001,
                "trade_contract_size": 100000.0,
                "volume_min": 0.01,
                "volume_max": 50.0,
                "volume_step": 0.01,
                "trade_stops_level": 10,
                "trade_allowed": True,
            },
            {
                "name": "GBPUSD.r",
                "digits": 5,
                "point": 0.00001,
                "trade_contract_size": 100000.0,
                "volume_min": 0.01,
                "volume_max": 50.0,
                "volume_step": 0.01,
                "trade_stops_level": 10,
                "trade_allowed": True,
            },
        ]

    def quote(self, account_id, symbol):
        self._record("quote", account_id=account_id, symbol=symbol)
        return {"symbol": symbol, "bid": 1.1, "ask": 1.1002}

    def candles(self, account_id, symbol, timeframe, count):
        self._record("candles", account_id=account_id, symbol=symbol)
        return [{"timestamp": "2026-01-01T00:00:00+00:00", "close": 1.1}]

    def positions(self, account_id):
        self._record("positions", account_id=account_id)
        return [
            {
                "ticket": 555,
                "symbol": "EURUSD.r",
                "type": 0,
                "volume": 0.1,
                "price_open": 1.1,
                "sl": 1.09,
                "tp": 1.12,
                "time": 1767225600,
                "profit": 12.5,
                "commission": -1.0,
                "swap": -0.2,
                "comment": "sig-1",
            },
            {
                "ticket": 556,
                "symbol": "GBPUSD.r",
                "type": 1,
                "volume": 0.2,
                "price_open": 1.25,
                "sl": 0,
                "tp": 0,
                "profit": -4.0,
            },
        ]

    def orders(self, account_id):
        self._record("orders", account_id=account_id)
        return [
            {
                "ticket": 777,
                "symbol": "EURUSD.r",
                "type": "stop",
                "side": "buy",
                "volume": 0.1,
                "price": 1.12,
                "sl": 1.1,
                "tp": 0,
            }
        ]

    def history(self, account_id, days=7):
        self._record("history", account_id=account_id, days=days)
        return [
            {
                "ticket": 900,
                "position_id": 555,
                "symbol": "EURUSD.r",
                "type": 0,
                "entry": 1,
                "volume": 0.1,
                "price": 1.12,
                "profit": 20.0,
                "commission": -1.0,
                "swap": -0.2,
                "fee": 0.0,
                "comment": "tp",
            }
        ]

    def status(self, account_id):
        self._record("status", account_id=account_id)
        return {
            "state": "connected",
            "terminal_available": True,
            "authenticated": True,
            "is_demo": True,
            "trade_allowed": True,
        }

    def send_order(self, account_id, payload):
        self._record("send_order", account_id=account_id, payload=payload)
        return {"retcode": self.retcode, "order": 4321, "volume": 0.1, "price": 1.1001}

    def modify_position(self, account_id, ticket, **kwargs):
        self._record("modify_position", account_id=account_id, ticket=ticket, **kwargs)
        return {"retcode": self.retcode}

    def close_position(self, account_id, ticket, volume=None):
        self._record("close_position", account_id=account_id, ticket=ticket)
        return {"retcode": self.retcode, "volume": 0.1, "price": 1.12}

    def cancel_order(self, account_id, ticket):
        self._record("cancel_order", account_id=account_id, ticket=ticket)
        return {"retcode": self.retcode}

    def order_result(self, account_id, client_order_id):
        self._record("order_result", account_id=account_id, client_order_id=client_order_id)
        return {"retcode": 10009, "order": 4321, "volume": 0.1, "price": 1.1}


def adapter(client=None, **overrides) -> MT5AccountAdapter:
    return MT5AccountAdapter(
        account(**overrides), CREDS, config=settings(), client=client or FakeClient()
    )


# --- identity -----------------------------------------------------------


def test_a_live_account_is_refused_before_a_client_is_used():
    with pytest.raises(LiveTradingRefused) as excinfo:
        MT5AccountAdapter(account(environment="live"), CREDS, config=settings(), client=FakeClient())
    assert excinfo.value.code == "LIVE_ACCOUNT_LOCKED"


def test_an_account_id_is_required():
    with pytest.raises(BrokerRejected):
        MT5AccountAdapter(account(id=""), CREDS, config=settings(), client=FakeClient())


def test_connect_creates_the_session_with_the_account_credentials():
    client = FakeClient()
    info = adapter(client).connect()

    started = client.calls[0]
    assert started[0] == "start_session"
    assert started[1]["login"] == "1234567"
    assert started[1]["password"] == "demo-password-value"
    assert started[1]["server"] == "EGM Securities-Demo"
    assert started[1]["environment"] == "demo"
    assert started[1]["symbols"] == ["EURUSD", "GBPUSD"]

    assert info.environment.value == "demo"
    assert info.is_demo is True
    assert info.currency == "USD"
    assert info.balance == 5000.0
    assert info.equity == 5010.0
    assert info.margin_used == 100.0
    assert info.margin_available == 4910.0
    assert info.masked_account.endswith("4567")


def test_a_gateway_live_report_is_refused_even_on_a_demo_request():
    client = FakeClient()
    client.is_demo = False
    with pytest.raises(LiveTradingRefused):
        adapter(client).connect()


def test_missing_credentials_are_refused_without_a_session():
    client = FakeClient()
    instance = MT5AccountAdapter(
        account(), {"login": "1"}, config=settings(), client=client
    )
    with pytest.raises(BrokerRejected) as excinfo:
        instance.connect()
    assert excinfo.value.code == "CREDENTIALS_INCOMPLETE"
    assert client.calls == []


# --- instruments and market data ---------------------------------------


def test_instruments_use_the_broker_contract_and_strip_the_suffix():
    instance = adapter()
    instance.connect()
    specs = instance.instruments()

    assert set(specs) == {"EURUSD", "GBPUSD"}
    eurusd = specs["EURUSD"]
    assert eurusd.broker_symbol == "EURUSD.r"
    assert eurusd.digits == 5
    assert eurusd.pip_size == pytest.approx(0.0001)
    assert eurusd.contract_size == 100000.0
    assert eurusd.volume_min == 0.01
    assert eurusd.volume_step == 0.01
    assert eurusd.min_stop_distance == pytest.approx(0.0001)


def test_quotes_are_read_through_the_gateway_with_the_application_symbol():
    client = FakeClient()
    instance = adapter(client)
    instance.connect()
    quotes = instance.quotes(["EURUSD"])

    assert quotes["EURUSD"].bid == 1.1
    assert quotes["EURUSD"].ask == 1.1002
    assert ("quote", {"account_id": ACCOUNT_ID, "symbol": "EURUSD"}) in [
        (name, kwargs) for name, kwargs in client.calls if name == "quote"
    ]


def test_candles_come_from_the_account_session():
    instance = adapter()
    instance.connect()
    rows = instance.candles("EURUSD", "H1", 5)
    assert rows and rows[0]["close"] == 1.1


# --- book ---------------------------------------------------------------


def test_positions_and_pending_orders_are_mapped_to_the_shared_models():
    instance = adapter()
    instance.connect()
    positions = instance.positions()
    orders = instance.pending_orders()

    assert [p.position_id for p in positions] == ["555", "556"]
    first = positions[0]
    assert first.symbol == "EURUSD"
    assert first.side is OrderSide.BUY
    assert first.volume == 0.1
    assert first.entry_price == 1.1
    assert first.stop_price == 1.09
    assert first.target_price == 1.12
    assert first.protected is True
    assert first.unrealised_pnl == 12.5
    assert first.commission == -1.0
    # An unprotected position is reported, never hidden.
    assert positions[1].protected is False

    assert orders and orders[0].order_id == "777"
    assert orders[0].side is OrderSide.BUY
    assert orders[0].order_type is OrderType.STOP
    assert orders[0].price == 1.12


def test_pending_orders_parse_the_gateway_shape_as_well_as_the_legacy_one():
    """Regression: the gateway publishes ``price_open``/``volume_current``.

    Reading only ``price``/``volume`` — the older client's spelling — made every
    pending MT5 order look like "none" against the real bridge. An empty list is
    the one answer that cannot be told apart from "there are no orders".
    """

    class BridgeShapeClient(FakeClient):
        def orders(self, account_id):
            self._record("orders", account_id=account_id)
            return [
                {
                    "ticket": 778,
                    "symbol": "EURUSD.r",
                    "type": "stop",
                    "type_code": 4,
                    "side": "buy",
                    "volume_current": 0.2,
                    "volume_initial": 0.2,
                    "price_open": 1.13,
                    "sl": 1.11,
                    "tp": 1.16,
                    "time_setup": 1767225600,
                }
            ]

    instance = adapter(client=BridgeShapeClient())
    instance.connect()

    pending = instance.pending_orders()

    assert len(pending) == 1
    assert pending[0].order_id == "778"
    assert pending[0].order_type is OrderType.STOP
    assert pending[0].side is OrderSide.BUY
    assert pending[0].volume == 0.2
    assert pending[0].price == 1.13
    assert pending[0].stop_price == 1.11
    assert pending[0].target_price == 1.16


# --- orders -------------------------------------------------------------


def _market_request(**overrides) -> OrderRequest:
    values = dict(
        client_order_id="coid-1",
        signal_id="sig-1",
        symbol="EURUSD",
        side=OrderSide.BUY,
        volume=0.1,
        stop_price=1.09,
        target_price=1.12,
        reference_price=1.1002,
        strategy="ema_trend",
    )
    values.update(overrides)
    return OrderRequest(**values)


def test_a_market_order_is_sent_as_a_deal_with_its_bracket():
    client = FakeClient()
    instance = adapter(client)
    instance.connect()

    result = instance.submit_order(_market_request())

    payload = [kwargs for name, kwargs in client.calls if name == "send_order"][-1]
    sent = payload["payload"]
    assert payload["account_id"] == ACCOUNT_ID
    assert sent["action"] == "deal"
    assert sent["symbol"] == "EURUSD"
    assert sent["side"] == "buy"
    assert sent["volume"] == 0.1
    assert sent["sl"] == 1.09
    assert sent["tp"] == 1.12
    assert sent["client_order_id"] == "coid-1"

    assert result.accepted is True
    assert result.status is OrderStatus.FILLED
    assert result.broker_order_id == "4321"
    assert result.filled_volume == 0.1


def test_a_pending_order_carries_its_price():
    client = FakeClient()
    instance = adapter(client)
    instance.connect()
    request = OrderRequest(
        client_order_id="coid-2",
        signal_id="sig-2",
        symbol="EURUSD",
        side=OrderSide.SELL,
        volume=0.1,
        stop_price=1.13,
        target_price=1.08,
        order_type=OrderType.LIMIT,
        price=1.11,
    )

    instance.submit_order(request)

    sent = [kwargs for name, kwargs in client.calls if name == "send_order"][-1]["payload"]
    assert sent["action"] == "pending"
    assert sent["order_type"] == "limit"
    assert sent["price"] == 1.11
    assert sent["side"] == "sell"


def test_a_rejected_retcode_is_reported_as_rejected():
    client = FakeClient()
    client.retcode = 10013
    instance = adapter(client)
    instance.connect()

    result = instance.submit_order(_market_request())

    assert result.accepted is False
    assert result.status is OrderStatus.REJECTED
    assert result.code == "10013"


def test_the_base_validation_runs_before_the_gateway():
    client = FakeClient()
    instance = adapter(client)
    instance.connect()

    with pytest.raises(BrokerRejected) as excinfo:
        instance.submit_order(_market_request(volume=0.015))
    assert excinfo.value.code == "VOLUME_STEP"
    assert not [name for name, _ in client.calls if name == "send_order"]

    with pytest.raises(BrokerRejected) as excinfo:
        instance.submit_order(_market_request(stop_price=1.10019))
    assert excinfo.value.code == "STOP_TOO_CLOSE"


def test_stop_and_target_changes_go_through_the_gateway():
    client = FakeClient()
    instance = adapter(client)
    instance.connect()

    modified = instance.modify_position("555", stop_price=1.095)
    closed = instance.close_position("555", volume=0.05)
    cancelled = instance.cancel_order("777")
    recorded = instance.order_result("coid-1")

    assert modified.accepted is True
    assert closed.accepted is True
    assert closed.filled_volume == 0.1
    assert cancelled.status is OrderStatus.CANCELLED
    assert recorded is not None and recorded.broker_order_id == "4321"

    names = [name for name, _ in client.calls]
    assert names.count("modify_position") == 1
    assert names.count("close_position") == 1
    assert names.count("cancel_order") == 1
    assert names.count("order_result") == 1


def test_a_modification_without_a_leg_is_refused_locally():
    instance = adapter()
    instance.connect()
    with pytest.raises(BrokerRejected):
        instance.modify_position("555")


def test_history_is_mapped_to_trade_records():
    instance = adapter()
    instance.connect()
    records = instance.trade_history(days=3)

    assert records and records[0].symbol == "EURUSD"
    assert records[0].closed is True
    assert records[0].profit == 20.0
    assert records[0].net == pytest.approx(18.8)


def test_health_reports_the_gateway_state_without_claiming_trade_readiness():
    instance = adapter()
    instance.connect()
    health = instance.health()

    assert health["broker"] == "mt5"
    assert health["state"] == "connected"
    assert health["healthy"] is True
    assert health["is_demo"] is True
    assert health["environment"] == "demo"


def test_health_reports_an_unreachable_gateway_instead_of_raising():
    """A down gateway is a report, not a crash: the probe path must survive it."""

    from app.broker.errors import BrokerError

    client = FakeClient()
    instance = adapter(client)
    instance.connect()
    client.fail = BrokerError("gateway refused the connection", code="GATEWAY_DOWN")

    health = instance.health()

    assert health["state"] == "gateway_unreachable"
    assert health["healthy"] is False
    assert health["code"] == "GATEWAY_DOWN"


def test_readiness_names_every_gate():
    ready = mt5_execution_readiness(
        account(), CREDS, config=settings(execution_layer_enabled=True)
    )
    gates = {row["gate"]: row["ok"] for row in ready["gates"]}
    assert gates == {
        "environment": True,
        "engine_wiring": True,
        "credentials": True,
        "gateway": True,
        "execution_layer": True,
        "symbols": True,
    }
    assert ready["ready"] is True

    blocked = mt5_execution_readiness(
        account(environment="live"), {}, config=settings(execution_layer_enabled=True)
    )
    assert blocked["ready"] is False
    off = {row["gate"] for row in blocked["gates"] if not row["ok"]}
    assert off >= {"environment", "credentials"}
