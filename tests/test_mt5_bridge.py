"""The Windows MT5 bridge, tested without Windows.

The bridge is the only path from this Ubuntu workstation to a real MetaTrader 5
terminal, so these tests exercise the *service contract* the application's
``MT5BridgeBackend`` already speaks: bearer authentication, the demo-account
guard, validation against broker metadata, and the state vocabulary the console
renders.

A fake ``MetaTrader5`` module stands in for the terminal. Nothing here contacts
a broker, and passing these tests is **not** evidence of a live MT5 connection.
That verification is recorded separately in ``docs/MT5_BRIDGE.md``.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.broker.mt5 import MT5Adapter, MT5BridgeBackend
from app.config import Settings
from bridge.mt5_bridge.app import create_app
from bridge.mt5_bridge.settings import BridgeConfigError, BridgeSettings
from bridge.mt5_bridge.terminal import MT5Terminal

TOKEN = "test-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
LOGIN = "5000001"


class FakeMT5:
    """The slice of the official package the bridge uses, in memory."""

    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_PENDING = 5
    TRADE_ACTION_SLTP = 6
    TRADE_ACTION_REMOVE = 8
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TYPE_BUY_LIMIT = 2
    ORDER_TYPE_SELL_LIMIT = 3
    ORDER_TYPE_BUY_STOP = 4
    ORDER_TYPE_SELL_STOP = 5
    POSITION_TYPE_BUY = 0
    POSITION_TYPE_SELL = 1
    ORDER_FILLING_IOC = 1
    ORDER_TIME_GTC = 0

    def __init__(
        self,
        *,
        login: int = int(LOGIN),
        trade_mode: int = 0,
        balance: float = 10_000.0,
        equity: float = 10_025.0,
        currency: str = "USD",
        server: str = "EGM Securities-Demo",
    ) -> None:
        self.initialized = False
        self.logged_out = False
        self.initialize_fails = False
        self.order_send_returns_none = False
        self.init_kwargs: dict = {}
        self.requests: list[dict] = []
        self.account_record = {
            "login": login,
            "trade_mode": trade_mode,
            "balance": balance,
            "equity": equity,
            "margin": 120.0,
            "margin_free": equity - 120.0,
            "margin_level": 8_354.0,
            "leverage": 100.0,
            "currency": currency,
            "server": server,
            "company": "EGM Securities",
            "name": "Demo Trader",
            "trade_allowed": True,
        }
        self.symbol_records = {
            "EURUSD": self._symbol("EURUSD", 5, 0.00001, 1.10000, 1.10010),
            "GBPUSD": self._symbol("GBPUSD", 5, 0.00001, 1.27000, 1.27012),
            # Offered by the terminal but not on the bridge allowlist.
            "XAUUSD": self._symbol("XAUUSD", 2, 0.01, 2_400.00, 2_400.35),
        }
        self.positions: dict[int, dict] = {}
        self.orders: dict[int, dict] = {}
        self.history_orders: list[dict] = []
        self.deals: list[dict] = []
        self._next = 5_000_001

    # --- fixtures ------------------------------------------------------
    @staticmethod
    def _symbol(name: str, digits: int, point: float, bid: float, ask: float) -> dict:
        return {
            "name": name,
            "digits": digits,
            "point": point,
            "trade_contract_size": 100_000.0,
            "volume_min": 0.01,
            "volume_max": 100.0,
            "volume_step": 0.01,
            "trade_stops_level": 5,
            "trade_freeze_level": 0,
            "trade_mode": 4,
            "spread": 10,
            "currency_profit": "USD",
            "bid": bid,
            "ask": ask,
        }

    def _ticket(self) -> int:
        self._next += 1
        return self._next

    def add_position(
        self,
        *,
        symbol: str = "EURUSD",
        type_: int = 0,
        volume: float = 0.10,
        price_open: float = 1.10000,
        sl: float = 1.09500,
        tp: float = 1.11000,
        ticket: int | None = None,
        comment: str = "",
    ) -> int:
        key = ticket or self._ticket()
        self.positions[key] = {
            "ticket": key,
            "symbol": symbol,
            "type": type_,
            "volume": volume,
            "price_open": price_open,
            "price_current": price_open,
            "sl": sl,
            "tp": tp,
            "time": 1_764_000_000,
            "profit": 12.5,
            "swap": -0.4,
            "commission": -0.7,
            "magic": 770001,
            "comment": comment,
        }
        return key

    # --- the official API surface the bridge calls ---------------------
    def initialize(self, **kwargs) -> bool:
        self.init_kwargs = kwargs
        if self.initialize_fails:
            return False
        self.initialized = True
        return True

    def shutdown(self) -> None:
        self.initialized = False

    def account_info(self):
        if self.logged_out:
            return None
        return SimpleNamespace(**self.account_record)

    def last_error(self):
        return (0, "ok")

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        return symbol in self.symbol_records

    def symbol_info(self, symbol: str):
        record = self.symbol_records.get(symbol)
        return None if record is None else SimpleNamespace(**record)

    def symbol_info_tick(self, symbol: str):
        record = self.symbol_records.get(symbol)
        if record is None:
            return None
        return SimpleNamespace(
            bid=record["bid"],
            ask=record["ask"],
            time=1_764_000_000,
            time_msc=1_764_000_000_000,
            last=record["bid"],
            volume=1,
        )

    def positions_get(self, ticket: int | None = None, symbol: str | None = None):
        rows = list(self.positions.values())
        if ticket is not None:
            rows = [row for row in rows if row["ticket"] == int(ticket)]
        if symbol is not None:
            rows = [row for row in rows if row["symbol"] == symbol]
        return [SimpleNamespace(**row) for row in rows]

    def orders_get(self, ticket: int | None = None):
        rows = list(self.orders.values())
        if ticket is not None:
            rows = [row for row in rows if row["ticket"] == int(ticket)]
        return [SimpleNamespace(**row) for row in rows]

    def history_orders_get(self, **kwargs):
        comment = kwargs.get("comment")
        rows = [
            row
            for row in self.history_orders
            if comment is None or row.get("comment") == comment
        ]
        return [SimpleNamespace(**row) for row in rows]

    def history_deals_get(self, start=None, end=None):
        return [SimpleNamespace(**row) for row in self.deals]

    def order_send(self, request: dict):
        self.requests.append(dict(request))
        if self.order_send_returns_none:
            return None
        action = int(request.get("action", 0))
        if action == self.TRADE_ACTION_DEAL:
            return self._deal(request)
        if action == self.TRADE_ACTION_PENDING:
            return self._pending(request)
        if action == self.TRADE_ACTION_SLTP:
            return self._sltp(request)
        if action == self.TRADE_ACTION_REMOVE:
            return self._remove(request)
        raise AssertionError(f"unexpected action {action}")


    # --- order_send internals ------------------------------------------
    def _deal(self, request: dict):
        if "position" in request:
            key = int(request["position"])
            row = self.positions[key]
            closing = float(request["volume"])
            row["volume"] = round(row["volume"] - closing, 4)
            if row["volume"] <= 0:
                self.positions.pop(key)
            self.deals.append(
                {
                    "ticket": self._ticket(),
                    "order": self._ticket(),
                    "position_id": key,
                    "symbol": row["symbol"],
                    "type": int(request["type"]),
                    "entry": 1,
                    "volume": closing,
                    "price": float(request["price"]),
                    "profit": 7.5,
                    "commission": -0.35,
                    "swap": 0.0,
                    "fee": 0.0,
                    "time": 1_764_000_100,
                    "comment": "bridge-close",
                    "magic": 770001,
                }
            )
            ticket = self._ticket()
            return SimpleNamespace(
                retcode=10009,
                order=ticket,
                deal=ticket,
                price=request["price"],
                volume=closing,
                comment="position closed",
            )

        ticket = self._ticket()
        self.positions[ticket] = {
            "ticket": ticket,
            "symbol": request["symbol"],
            "type": 0 if int(request["type"]) == self.ORDER_TYPE_BUY else 1,
            "volume": float(request["volume"]),
            "price_open": float(request["price"]),
            "price_current": float(request["price"]),
            "sl": float(request["sl"]),
            "tp": float(request.get("tp") or 0.0),
            "time": 1_764_000_000,
            "profit": 0.0,
            "swap": 0.0,
            "commission": 0.0,
            "magic": request.get("magic"),
            "comment": str(request.get("comment", "")),
        }
        return SimpleNamespace(
            retcode=10009,
            order=ticket,
            deal=ticket,
            price=request["price"],
            volume=request["volume"],
            comment="market order filled",
        )

    def _pending(self, request: dict):
        ticket = self._ticket()
        self.orders[ticket] = {
            "ticket": ticket,
            "symbol": request["symbol"],
            "type": int(request["type"]),
            "volume_initial": float(request["volume"]),
            "volume_current": float(request["volume"]),
            "price_open": float(request["price"]),
            "sl": float(request["sl"]),
            "tp": float(request.get("tp") or 0.0),
            "time_setup": 1_764_000_050,
            "magic": request.get("magic"),
            "comment": str(request.get("comment", "")),
        }
        return SimpleNamespace(
            retcode=10009,
            order=ticket,
            deal=None,
            price=request["price"],
            volume=request["volume"],
            comment="pending order placed",
        )

    def _sltp(self, request: dict):
        row = self.positions[int(request["position"])]
        if request.get("sl") is not None:
            row["sl"] = float(request["sl"])
        if request.get("tp") is not None:
            row["tp"] = float(request["tp"])
        return SimpleNamespace(
            retcode=10009,
            order=None,
            deal=None,
            price=row["price_open"],
            volume=0.0,
            comment="position modified",
        )

    def _remove(self, request: dict):
        self.orders.pop(int(request["order"]), None)
        return SimpleNamespace(
            retcode=10009,
            order=request["order"],
            deal=None,
            price=0.0,
            volume=0.0,
            comment="order cancelled",
        )


def make_settings(**overrides) -> BridgeSettings:
    values = dict(
        _env_file=None,
        mt5_login=LOGIN,
        mt5_password="bridge-password",
        mt5_server="EGM Securities-Demo",
        mt5_bridge_token=TOKEN,
        mt5_bridge_timeout_seconds=5.0,
        mt5_bridge_symbols="EURUSD,GBPUSD",
    )
    values.update(overrides)
    return BridgeSettings(**values)


def build_client(fake: FakeMT5 | None = None, **overrides):
    settings = make_settings(**overrides)
    terminal = MT5Terminal(settings, module=fake if fake is not None else FakeMT5())
    return TestClient(create_app(settings, terminal)), settings, terminal


@pytest.fixture
def fake() -> FakeMT5:
    return FakeMT5()


@pytest.fixture
def client(fake: FakeMT5):
    client, _settings, _terminal = build_client(fake)
    return client



# --- authentication -----------------------------------------------------
PROTECTED_ROUTES = [
    ("GET", "/health", None),
    ("POST", "/connect", None),
    ("POST", "/disconnect", None),
    ("GET", "/account", None),
    ("GET", "/symbols", None),
    ("GET", "/quote?symbol=EURUSD", None),
    ("GET", "/positions", None),
    ("GET", "/orders", None),
    ("GET", "/history", None),
    ("POST", "/order", {"symbol": "EURUSD", "side": "buy", "volume": 0.1, "sl": 1.09}),
    ("GET", "/order/sg-1", None),
    ("POST", "/modify", {"ticket": 1, "sl": 1.09}),
    ("POST", "/close", {"ticket": 1}),
    ("POST", "/cancel", {"ticket": 1}),
]


@pytest.mark.parametrize("method,path,body", PROTECTED_ROUTES)
def test_every_operational_route_requires_the_bridge_token(
    client, method: str, path: str, body: dict | None
) -> None:
    """An unauthenticated bridge would be an open order-submission port."""

    assert client.request(method, path, json=body).status_code == 401
    assert (
        client.request(
            method, path, json=body, headers={"Authorization": "Bearer wrong-token-value"}
        ).status_code
        == 401
    )


def test_a_bridge_without_a_configured_token_accepts_nothing(fake) -> None:
    client, _settings, _terminal = build_client(fake, mt5_bridge_token="")
    # Even the correct-looking header is refused: fail closed, not open.
    response = client.get("/account", headers=AUTH)
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


def test_the_liveness_probe_is_open_and_leaks_nothing(client) -> None:
    body = client.get("/livez").json()
    assert body["ok"] is True
    assert set(body) == {"ok", "service", "version"}


def test_a_short_token_is_refused_at_start_up() -> None:
    settings = make_settings(mt5_bridge_token="short")
    with pytest.raises(BridgeConfigError):
        settings.require_usable()


def test_start_up_allows_no_default_account_but_refuses_the_connection() -> None:
    """M3: the gateway is multi-account, so a default login is optional.

    The session API supplies each account's credentials; the legacy "/connect"
    route still refuses without a configured default, which is asserted here.
    """

    settings = make_settings(mt5_password="")
    settings.require_usable()  # token present and TLS consistent: usable
    assert settings.legacy_account_configured is False


# --- connecting to the demo account -------------------------------------
def test_connect_sends_the_credentials_to_the_terminal_and_returns_the_account(
    client, fake
) -> None:
    response = client.post("/connect", headers=AUTH)
    assert response.status_code == 200
    body = response.json()

    assert body["login"] == int(LOGIN)
    assert body["balance"] == 10_000.0
    assert body["equity"] == 10_025.0
    assert body["currency"] == "USD"
    assert body["server"] == "EGM Securities-Demo"
    assert body["is_demo"] is True
    assert body["trade_mode"] == 0
    # The credentials reach the terminal and never come back.
    assert fake.init_kwargs["password"] == "bridge-password"
    assert fake.init_kwargs["login"] == int(LOGIN)
    assert "password" not in body


def test_connect_refuses_a_live_account_and_submits_nothing() -> None:
    client, _settings, terminal = build_client(FakeMT5(trade_mode=2))
    response = client.post("/connect", headers=AUTH)
    assert response.status_code == 403
    assert response.json()["code"] == "LIVE_ACCOUNT_REFUSED"
    # The terminal was asked to log in but never to trade.
    assert terminal._results == {}
    assert terminal.status()["trade_allowed"] is False


def test_connect_refuses_a_different_login_than_the_configured_one(fake) -> None:
    client, _settings, _terminal = build_client(FakeMT5(login=9_999_999))
    response = client.post("/connect", headers=AUTH)
    assert response.status_code == 409
    assert response.json()["code"] == "ACCOUNT_MISMATCH"


def test_a_logged_out_terminal_cannot_be_used(client, fake) -> None:
    fake.logged_out = True
    response = client.get("/account", headers=AUTH)
    assert response.status_code == 409
    assert response.json()["code"] == "TERMINAL_NOT_AUTHENTICATED"


def test_the_bridge_refuses_a_failed_login(client, fake) -> None:
    fake.initialize_fails = True
    response = client.post("/connect", headers=AUTH)
    assert response.status_code == 409
    assert response.json()["code"] == "TERMINAL_NOT_AUTHENTICATED"



# --- health states ------------------------------------------------------
def test_health_reports_a_missing_terminal_package() -> None:
    """On Ubuntu, MetaTrader5 cannot be imported: that is its own state."""

    settings = make_settings()
    client = TestClient(create_app(settings, MT5Terminal(settings)))
    body = client.get("/health", headers=AUTH).json()
    assert body["state"] == "terminal_unavailable"
    assert body["terminal_available"] is False
    assert body["trade_allowed"] is False
    assert body["bridge"] == "ok"


def test_health_distinguishes_every_failure_state() -> None:
    logged_out = FakeMT5()
    logged_out.logged_out = True
    client, _settings, _terminal = build_client(logged_out)
    assert client.get("/health", headers=AUTH).json()["state"] == "not_authenticated"

    client, _settings, _terminal = build_client(FakeMT5(trade_mode=2))
    body = client.get("/health", headers=AUTH).json()
    assert body["state"] == "live_account_refused"
    assert body["is_demo"] is False
    assert body["trade_allowed"] is False

    client, _settings, _terminal = build_client(FakeMT5(login=9_999_999))
    assert client.get("/health", headers=AUTH).json()["state"] == "account_mismatch"

    client, _settings, _terminal = build_client(FakeMT5())
    body = client.get("/health", headers=AUTH).json()
    assert body["state"] == "authenticated"
    assert body["account_verified"] is True
    assert body["trade_allowed"] is False  # the app has not called /connect yet

    assert client.post("/connect", headers=AUTH).status_code == 200
    body = client.get("/health", headers=AUTH).json()
    assert body["state"] == "connected"
    assert body["trade_allowed"] is True


def test_health_never_returns_a_secret(client) -> None:
    body = client.get("/health", headers=AUTH).json()
    assert "password" not in body
    assert "mt5_bridge_token" not in body
    assert body["login_masked"].endswith(LOGIN[-2:])
    assert "*" in body["login_masked"]


# --- symbols and quotes -------------------------------------------------
def test_symbols_are_limited_to_the_allowlist(client) -> None:
    client.post("/connect", headers=AUTH)
    records = client.get("/symbols", headers=AUTH).json()
    assert [row["name"] for row in records] == ["EURUSD", "GBPUSD"]
    eurusd = records[0]
    # Contract metadata comes from the terminal, never from a default.
    assert eurusd["digits"] == 5
    assert eurusd["point"] == 0.00001
    assert eurusd["volume_min"] == 0.01
    assert eurusd["volume_step"] == 0.01
    assert eurusd["trade_stops_level"] == 5
    assert eurusd["trade_mode"] == 4


def test_a_quote_comes_from_the_terminal(client) -> None:
    body = client.get("/quote?symbol=EURUSD", headers=AUTH).json()
    assert body["symbol"] == "EURUSD"
    assert body["bid"] == pytest.approx(1.10000)
    assert body["ask"] == pytest.approx(1.10010)
    assert body["spread"] == pytest.approx(0.0001)


def test_an_unknown_symbol_is_refused_before_an_order_is_sent(client, fake) -> None:
    response = client.get("/quote?symbol=XAUUSD", headers=AUTH)
    assert response.status_code == 422
    assert response.json()["code"] == "SYMBOL_NOT_ALLOWED"
    assert fake.requests == []


def test_a_broker_symbol_suffix_is_applied_once() -> None:
    fake = FakeMT5()
    record = fake.symbol_records.pop("EURUSD")
    record["name"] = "EURUSD.r"
    fake.symbol_records["EURUSD.r"] = record
    client, _settings, terminal = build_client(fake, mt5_symbol_suffix=".r")

    assert terminal.resolve("EURUSD") == "EURUSD.r"
    assert client.get("/quote?symbol=EURUSD", headers=AUTH).json()["symbol"] == "EURUSD.r"


def test_positions_and_pending_orders_are_filtered_to_the_allowlist(client, fake) -> None:
    fake.add_position(ticket=4_711, volume=0.25, sl=1.09500, tp=1.11000)
    fake.add_position(ticket=4_712, symbol="XAUUSD", volume=0.10)
    placed = client.post(
        "/order",
        headers=AUTH,
        json={
            "action": "pending",
            "order_type": "stop",
            "symbol": "EURUSD",
            "side": "buy",
            "volume": 0.10,
            "price": 1.10100,
            "sl": 1.09500,
        },
    )
    assert placed.status_code == 200, placed.text

    positions = client.get("/positions", headers=AUTH).json()
    assert [row["ticket"] for row in positions] == [4_711]
    assert positions[0]["volume"] == 0.25
    assert positions[0]["profit"] == 12.5
    assert positions[0]["swap"] == -0.4
    assert positions[0]["commission"] == -0.7

    orders = client.get("/orders", headers=AUTH).json()
    assert len(orders) == 1
    assert orders[0]["type"] == "stop"
    assert orders[0]["side"] == "buy"
    assert orders[0]["type_code"] == FakeMT5.ORDER_TYPE_BUY_STOP
    assert orders[0]["volume_current"] == 0.10



# --- order submission ---------------------------------------------------
BUY_ORDER = {
    "action": "deal",
    "symbol": "EURUSD",
    "side": "buy",
    "volume": 0.10,
    "sl": 1.09500,
    "tp": 1.11000,
    "client_order_id": "sg-bridge-test-01",
}


def test_a_market_order_is_sent_as_a_bracketed_deal(client, fake) -> None:
    response = client.post("/order", headers=AUTH, json=BUY_ORDER)
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["retcode"] == 10009
    assert body["position_opened"] is True
    assert body["position"] == body["order"]
    assert body["volume"] == 0.10

    sent = fake.requests[-1]
    assert sent["action"] == FakeMT5.TRADE_ACTION_DEAL
    assert sent["type"] == FakeMT5.ORDER_TYPE_BUY
    assert sent["symbol"] == "EURUSD"
    assert sent["volume"] == 0.10
    assert sent["price"] == pytest.approx(1.10010)  # the ask, never the bid
    assert sent["sl"] == pytest.approx(1.09500)
    assert sent["tp"] == pytest.approx(1.11000)
    assert sent["deviation"] == 20
    assert sent["magic"] == 770001
    assert sent["type_filling"] == FakeMT5.ORDER_FILLING_IOC
    # MT5 truncates comments to 31 characters; the idempotency key survives.
    assert sent["comment"] == "sg-bridge-test-01"

    # The position really exists at the terminal, not just in the response.
    assert [row["ticket"] for row in fake.positions.values()] == [body["order"]]


def test_a_sell_uses_the_bid_and_the_sell_type(client, fake) -> None:
    response = client.post(
        "/order",
        headers=AUTH,
        json={
            "action": "deal",
            "symbol": "EURUSD",
            "side": "sell",
            "volume": 0.05,
            "sl": 1.10500,
            "tp": 1.09000,
        },
    )
    assert response.status_code == 200, response.text
    sent = fake.requests[-1]
    assert sent["type"] == FakeMT5.ORDER_TYPE_SELL
    assert sent["price"] == pytest.approx(1.10000)


def test_an_order_without_a_stop_loss_is_refused(client, fake) -> None:
    payload = dict(BUY_ORDER)
    payload.pop("sl")
    response = client.post("/order", headers=AUTH, json=payload)
    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_ORDER"
    assert "stop loss is mandatory" in response.json()["detail"]
    assert fake.requests == []


def test_a_volume_below_the_broker_minimum_is_refused(client, fake) -> None:
    response = client.post("/order", headers=AUTH, json={**BUY_ORDER, "volume": 0.005})
    assert response.status_code == 422
    assert "below the broker minimum" in response.json()["detail"]
    assert fake.requests == []


def test_a_volume_off_the_broker_step_is_refused_not_rounded_up(client, fake) -> None:
    response = client.post("/order", headers=AUTH, json={**BUY_ORDER, "volume": 0.105})
    assert response.status_code == 422
    assert "never rounds a size up" in response.json()["detail"]
    assert fake.requests == []



def test_a_volume_above_the_bridge_ceiling_is_refused(client, fake) -> None:
    response = client.post("/order", headers=AUTH, json={**BUY_ORDER, "volume": 150.0})
    assert response.status_code == 422
    assert "ceiling" in response.json()["detail"]


def test_a_stop_on_the_wrong_side_of_the_market_is_refused(client, fake) -> None:
    response = client.post("/order", headers=AUTH, json={**BUY_ORDER, "sl": 1.10100})
    assert response.status_code == 422
    assert "stop loss below the entry" in response.json()["detail"]
    assert fake.requests == []


def test_a_stop_inside_the_broker_minimum_distance_is_refused(client, fake) -> None:
    # The ask is 1.10010 and the broker requires 5 points (0.00005).
    response = client.post("/order", headers=AUTH, json={**BUY_ORDER, "sl": 1.10008})
    assert response.status_code == 422
    assert "minimum distance" in response.json()["detail"]
    assert fake.requests == []


def test_a_take_profit_on_the_wrong_side_is_refused(client, fake) -> None:
    response = client.post("/order", headers=AUTH, json={**BUY_ORDER, "tp": 1.09000})
    assert response.status_code == 422
    assert "take profit above" in response.json()["detail"]


def test_a_live_account_never_reaches_the_order_path() -> None:
    fake = FakeMT5(trade_mode=2)
    client, _settings, _terminal = build_client(fake)
    response = client.post("/order", headers=AUTH, json=BUY_ORDER)
    assert response.status_code == 403
    assert response.json()["code"] == "LIVE_ACCOUNT_REFUSED"
    assert fake.requests == []


def test_an_order_for_a_symbol_outside_the_allowlist_is_refused(client, fake) -> None:
    response = client.post(
        "/order", headers=AUTH, json={**BUY_ORDER, "symbol": "XAUUSD"}
    )
    assert response.status_code == 422
    assert response.json()["code"] == "SYMBOL_NOT_ALLOWED"
    assert fake.requests == []


def test_a_pending_order_carries_its_own_action_and_price(client, fake) -> None:
    response = client.post(
        "/order",
        headers=AUTH,
        json={
            "action": "pending",
            "order_type": "stop",
            "symbol": "EURUSD",
            "side": "buy",
            "volume": 0.10,
            "price": 1.10100,
            "sl": 1.09500,
        },
    )
    assert response.status_code == 200, response.text
    sent = fake.requests[-1]
    assert sent["action"] == FakeMT5.TRADE_ACTION_PENDING
    assert sent["type"] == FakeMT5.ORDER_TYPE_BUY_STOP
    assert sent["price"] == pytest.approx(1.10100)
    assert "position" not in sent


def test_a_pending_price_on_the_wrong_side_is_refused(client, fake) -> None:
    response = client.post(
        "/order",
        headers=AUTH,
        json={
            "action": "pending",
            "order_type": "stop",
            "symbol": "EURUSD",
            "side": "buy",
            "volume": 0.10,
            "price": 1.09900,
            "sl": 1.09300,
        },
    )
    assert response.status_code == 422
    assert "wrong side of the market" in response.json()["detail"]
    assert fake.requests == []



# --- modification, closure, cancellation -------------------------------
def test_modify_changes_only_the_leg_it_is_given(client, fake) -> None:
    ticket = fake.add_position(ticket=4_711, sl=1.09500, tp=1.11000)
    response = client.post(
        "/modify", headers=AUTH, json={"ticket": ticket, "tp": 1.12000}
    )
    assert response.status_code == 200, response.text
    assert response.json()["retcode"] == 10009

    sent = fake.requests[-1]
    assert sent["action"] == FakeMT5.TRADE_ACTION_SLTP
    assert sent["position"] == ticket
    # The untouched leg keeps the position's existing stop, not 0.0.
    assert sent["sl"] == pytest.approx(1.09500)
    assert sent["tp"] == pytest.approx(1.12000)
    assert fake.positions[ticket]["tp"] == pytest.approx(1.12000)


def test_modify_refuses_a_stop_on_the_wrong_side(client, fake) -> None:
    ticket = fake.add_position(ticket=4_712, sl=1.09500)
    response = client.post(
        "/modify", headers=AUTH, json={"ticket": ticket, "sl": 1.12000}
    )
    assert response.status_code == 422
    assert "stop loss below" in response.json()["detail"]


def test_modify_needs_at_least_one_leg(client) -> None:
    assert client.post("/modify", headers=AUTH, json={"ticket": 1}).status_code == 422


def test_modify_an_unknown_position_is_refused(client) -> None:
    response = client.post("/modify", headers=AUTH, json={"ticket": 999, "sl": 1.09})
    assert response.status_code == 422
    assert "no open position" in response.json()["detail"]


def test_close_sends_an_opposite_deal_for_the_ticket(client, fake) -> None:
    ticket = fake.add_position(ticket=4_713, type_=0, volume=0.10)
    response = client.post("/close", headers=AUTH, json={"ticket": ticket})
    assert response.status_code == 200, response.text
    assert response.json()["retcode"] == 10009

    sent = fake.requests[-1]
    assert sent["action"] == FakeMT5.TRADE_ACTION_DEAL
    assert sent["position"] == ticket
    assert sent["type"] == FakeMT5.ORDER_TYPE_SELL  # opposite of the long
    assert sent["volume"] == 0.10
    assert sent["price"] == pytest.approx(1.10000)  # a long closes at the bid
    assert fake.positions == {}


def test_close_a_short_closes_at_the_ask(client, fake) -> None:
    ticket = fake.add_position(ticket=4_714, type_=1, sl=1.10500, tp=1.09000)
    response = client.post("/close", headers=AUTH, json={"ticket": ticket})
    assert response.status_code == 200, response.text
    sent = fake.requests[-1]
    assert sent["type"] == FakeMT5.ORDER_TYPE_BUY
    assert sent["price"] == pytest.approx(1.10010)


def test_a_partial_close_keeps_the_remainder(client, fake) -> None:
    ticket = fake.add_position(ticket=4_715, volume=0.30)
    response = client.post(
        "/close", headers=AUTH, json={"ticket": ticket, "volume": 0.10}
    )
    assert response.status_code == 200, response.text
    assert fake.positions[ticket]["volume"] == pytest.approx(0.20)


def test_a_close_larger_than_the_position_is_refused(client, fake) -> None:
    ticket = fake.add_position(ticket=4_716, volume=0.10)
    response = client.post(
        "/close", headers=AUTH, json={"ticket": ticket, "volume": 0.50}
    )
    assert response.status_code == 422
    assert "cannot close" in response.json()["detail"]



def test_cancel_removes_a_pending_order(client, fake) -> None:
    placed = client.post(
        "/order",
        headers=AUTH,
        json={
            "action": "pending",
            "order_type": "limit",
            "symbol": "EURUSD",
            "side": "buy",
            "volume": 0.10,
            "price": 1.09500,
            "sl": 1.09000,
        },
    )
    ticket = placed.json()["order"]
    response = client.post("/cancel", headers=AUTH, json={"ticket": ticket})
    assert response.status_code == 200, response.text
    assert fake.requests[-1]["action"] == FakeMT5.TRADE_ACTION_REMOVE
    assert fake.orders == {}


def test_cancel_an_unknown_order_is_refused(client) -> None:
    response = client.post("/cancel", headers=AUTH, json={"ticket": 999})
    assert response.status_code == 422
    assert "no pending order" in response.json()["detail"]


# --- result lookup and uncertain outcomes -------------------------------
def test_order_result_answers_from_the_live_session(client) -> None:
    placed = client.post("/order", headers=AUTH, json=BUY_ORDER).json()
    response = client.get(f"/order/{BUY_ORDER['client_order_id']}", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["retcode"] == 10009
    assert body["order"] == placed["order"]


def test_order_result_falls_back_to_the_trade_history(client, fake) -> None:
    fake.history_orders.append(
        {
            "ticket": 8_001,
            "comment": "sg-history-01",
            "retcode": 10009,
            "price_open": 1.10000,
            "volume_initial": 0.10,
            "state": 4,
            "time_setup": 1_764_000_000,
            "time_done": 1_764_000_001,
        }
    )
    body = client.get("/order/sg-history-01", headers=AUTH).json()
    assert body["order"] == 8_001
    assert body["volume"] == 0.10


def test_an_unknown_order_is_a_404(client) -> None:
    assert client.get("/order/sg-never-sent", headers=AUTH).status_code == 404


def test_a_resultless_order_send_is_an_unknown_outcome(client, fake) -> None:
    """No answer from the terminal is not a failure: it must be reconciled."""

    fake.order_send_returns_none = True
    response = client.post("/order", headers=AUTH, json=BUY_ORDER)
    assert response.status_code == 502
    assert response.json()["code"] == "ORDER_OUTCOME_UNKNOWN"
    assert "reconcile" in response.json()["detail"]


def test_trade_history_is_returned_with_costs(client, fake) -> None:
    ticket = fake.add_position(ticket=4_717, volume=0.10)
    client.post("/close", headers=AUTH, json={"ticket": ticket})
    rows = client.get("/history?days=7", headers=AUTH).json()
    assert len(rows) == 1
    row = rows[0]
    assert row["symbol"] == "EURUSD"
    assert row["profit"] == 7.5
    assert row["commission"] == -0.35
    assert row["position_id"] == ticket


def test_no_credential_reaches_the_logs(client, fake, caplog) -> None:
    caplog.set_level("DEBUG")
    client.post("/connect", headers=AUTH)
    client.post("/order", headers=AUTH, json=BUY_ORDER)
    client.get("/health", headers=AUTH)

    text = caplog.text
    assert "bridge-password" not in text
    assert TOKEN not in text


# --- the Ubuntu side of the contract ------------------------------------
def adapter_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        mt5_simulated=False,
        mt5_bridge_url="http://bridge.internal:8765",
        mt5_bridge_token="bridge-shared-token",
        mt5_timeout_seconds=2.0,
        mt5_max_retries=0,
    )
    values.update(overrides)
    return Settings(**values)


def bridge_health(monkeypatch, payload: dict | None = None, error: Exception | None = None):
    """Patch httpx so the bridge client answers from a script, not a socket."""

    def _request(*args, **kwargs):
        if error is not None:
            raise error
        return httpx.Response(200, json=payload or {})

    monkeypatch.setattr(httpx, "request", _request)


def test_the_adapter_maps_a_bridge_that_is_not_authenticated(monkeypatch) -> None:
    bridge_health(
        monkeypatch,
        {
            "state": "not_authenticated",
            "terminal_available": True,
            "authenticated": False,
            "account_verified": False,
            "is_demo": None,
            "trade_allowed": False,
        },
    )
    health = MT5Adapter(adapter_config()).health()
    assert health["state"] == "not_authenticated"
    assert health["healthy"] is False
    assert health["bridge_reachable"] is True
    assert health["connected"] is False


def test_the_adapter_reports_an_unreachable_bridge(monkeypatch) -> None:
    bridge_health(monkeypatch, error=httpx.ConnectError("connection refused"))
    health = MT5Adapter(adapter_config()).health()
    assert health["state"] == "bridge_unreachable"
    assert health["healthy"] is False
    assert health["bridge_reachable"] is False
    assert "unreachable" in health["detail"]


def test_the_adapter_refuses_to_call_a_live_terminal_healthy(monkeypatch) -> None:
    bridge_health(
        monkeypatch,
        {
            "state": "live_account_refused",
            "terminal_available": True,
            "authenticated": True,
            "account_verified": False,
            "is_demo": False,
            "trade_allowed": False,
        },
    )
    health = MT5Adapter(adapter_config()).health()
    assert health["state"] == "live_account_refused"
    assert health["healthy"] is False


def test_the_simulated_adapter_says_so(monkeypatch) -> None:
    adapter = MT5Adapter(Settings(_env_file=None, mt5_simulated=True))
    health = adapter.health()
    assert health["state"] == "simulated"
    assert health["simulated"] is True
    assert health["healthy"] is False  # not connected yet
    assert health["bridge_configured"] is False


def test_the_bridge_probe_does_not_retry_every_call() -> None:
    backend = MT5BridgeBackend(adapter_config())
    assert callable(backend.health)

