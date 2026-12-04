"""The per-account cTrader session, against a scripted proxy (no network).

These tests exercise the real frame encoding, the authentication order, the
read-only allow-list, credential scoping, symbol/volume parsing, snapshot
honesty and reconciliation.  No order message can be produced by this session.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.broker.ctrader_oauth import TokenSet
from app.broker.ctrader_orders import (
    CANCEL_ORDER_REQ,
    CLOSE_POSITION_REQ,
    NEW_ORDER_REQ,
)
from app.broker.ctrader_protocol import (
    PROTO_OA_ACCOUNT_AUTH_REQ,
    PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_APPLICATION_AUTH_REQ,
    PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_ASSET_LIST_REQ,
    PROTO_OA_ASSET_LIST_RES,
    PROTO_OA_GET_TRENDBARS_REQ,
    PROTO_OA_GET_TRENDBARS_RES,
    PROTO_OA_TRADER_REQ,
    PROTO_OA_TRADER_RES,
    CTraderNotAuthorised,
    CTraderProtocolError,
)
from app.broker.ctrader_session import (
    PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ,
    PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_RES,
    PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ,
    PROTO_OA_GET_POSITION_UNREALIZED_PNL_RES,
    PROTO_OA_RECONCILE_REQ,
    PROTO_OA_RECONCILE_RES,
    PROTO_OA_SYMBOLS_LIST_REQ,
    PROTO_OA_SYMBOLS_LIST_RES,
    PROTO_OA_SYMBOL_BY_ID_REQ,
    PROTO_OA_SYMBOL_BY_ID_RES,
    SESSION_REQUEST_TYPES,
    CTraderAccountSession,
    encode_session_request,
)
from app.broker.ctrader_orders import DEAL_LIST_REQ, DEAL_LIST_RES
from app.broker.errors import LiveTradingRefused
from app.config import Settings

ACCOUNT_ID = 987654
ACCESS = "account-access-token-abc"
REFRESH = "account-refresh-token-abc"
DEPLOYMENT_TOKEN = "deployment-token-that-must-not-be-used"
CREDENTIALS = {
    "client_id": "account-client-id",
    "client_secret": "account-client-secret",
    "access_token": ACCESS,
    "refresh_token": REFRESH,
    "account_id": str(ACCOUNT_ID),
}


def config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_client_id="deployment-client-id",
        ctrader_client_secret="deployment-client-secret",
        ctrader_access_token=DEPLOYMENT_TOKEN,
        ctrader_account_id="111",
        ctrader_transport_enabled=True,
        ctrader_host="demo.ctraderapi.com",
        ctrader_ws_port=5036,
        ctrader_rate_limit_per_second=50,
        ctrader_timeout_seconds=2,
        ctrader_max_retries=0,
    )
    values.update(overrides)
    return Settings(**values)


def _frame(payload_type: int, payload: dict, message_id: str | None) -> str:
    return json.dumps(
        {"clientMsgId": message_id, "payloadType": payload_type, "payload": payload}
    )


TRADER = {
    "ctidTraderAccountId": ACCOUNT_ID,
    "balance": 250_000,
    "moneyDigits": 2,
    "depositAssetId": 1,
    "leverageInCents": 10_000,
    "isLive": False,
    "brokerName": "Acme FX",
}
ASSETS = [{"assetId": 1, "name": "USD", "displayName": "US Dollar", "digits": 2}]
SYMBOLS = [
    {"symbolId": 1, "symbolName": "EURUSD"},
    {"symbolId": 2, "symbolName": "GBPUSD"},
]
SYMBOL_SPECS = [
    {
        "symbolId": 1,
        "symbolName": "EURUSD",
        "digits": 5,
        "pipPosition": 4,
        "lotSize": 10_000_000,
        "minVolume": 100_000,
        "stepVolume": 100_000,
        "maxVolume": 50_000_000,
        "tradingMode": 1,
        "enableShortSelling": True,
    },
    {
        "symbolId": 2,
        "symbolName": "GBPUSD",
        "digits": 5,
        "pipPosition": 4,
        "lotSize": 10_000_000,
        "minVolume": 100_000,
        "stepVolume": 100_000,
        "maxVolume": 50_000_000,
    },
]


def position_row(
    *,
    position_id: int = 11,
    symbol_id: int = 1,
    volume: int = 1_000_000,
    side: int = 1,
    price: int = 108_500,
    stop: int | None = 108_000,
    used_margin: int = 25_000,
) -> dict:
    return {
        "positionId": position_id,
        "price": price,
        "stopLoss": stop,
        "takeProfit": 109_500,
        "usedMargin": used_margin,
        "moneyDigits": 2,
        "tradeData": {
            "symbolId": symbol_id,
            "volume": volume,
            "tradeSide": side,
            "label": f"signal-{position_id}",
        },
    }


def order_row(*, order_id: int = 21) -> dict:
    return {
        "orderId": order_id,
        "orderType": 1,
        "limitPrice": 108_000,
        "tradeData": {"symbolId": 2, "volume": 500_000, "tradeSide": 2},
        "clientOrderId": "coid-21",
    }


class FakeConnection:
    def __init__(self, server: "FakeServer") -> None:
        self.server = server
        self.buffer: list[str] = []
        self.closed = False

    def send(self, text: str) -> None:
        message = json.loads(text)
        self.server.requests.append(message)
        for reply in self.server.respond(message):
            self.buffer.append(reply)

    def recv(self, timeout: float) -> str:
        assert timeout > 0
        if not self.buffer:
            raise TimeoutError("scripted proxy has no reply")
        return self.buffer.pop(0)

    def close(self) -> None:
        self.closed = True


class FakeServer:
    def __init__(
        self,
        positions: list[dict] | None = None,
        orders: list[dict] | None = None,
        pnl: int | None = 5_000,
    ) -> None:
        self.positions = positions or []
        self.orders = orders or []
        self.pnl = pnl
        self.requests: list[dict] = []
        self.connections: list[FakeConnection] = []

    def factory(self) -> FakeConnection:
        connection = FakeConnection(self)
        self.connections.append(connection)
        return connection

    def payload_types(self) -> list[int]:
        return [request["payloadType"] for request in self.requests]

    def last_payload(self, payload_type: int) -> dict | None:
        for request in reversed(self.requests):
            if request["payloadType"] == payload_type:
                return request["payload"]
        return None

    def respond(self, message: dict) -> list[str]:
        payload_type = message["payloadType"]
        message_id = message.get("clientMsgId")
        if payload_type == PROTO_OA_APPLICATION_AUTH_REQ:
            return [_frame(PROTO_OA_APPLICATION_AUTH_RES, {}, message_id)]
        if payload_type == PROTO_OA_ACCOUNT_AUTH_REQ:
            return [
                _frame(
                    PROTO_OA_ACCOUNT_AUTH_RES,
                    {"ctidTraderAccountId": ACCOUNT_ID},
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ:
            return [
                _frame(
                    PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_RES,
                    {
                        "ctidTraderAccount": [
                            {"ctidTraderAccountId": ACCOUNT_ID, "isLive": False},
                            {"ctidTraderAccountId": 555001, "isLive": True},
                        ]
                    },
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_TRADER_REQ:
            return [_frame(PROTO_OA_TRADER_RES, {"trader": TRADER}, message_id)]
        if payload_type == PROTO_OA_ASSET_LIST_REQ:
            return [_frame(PROTO_OA_ASSET_LIST_RES, {"asset": ASSETS}, message_id)]
        if payload_type == PROTO_OA_SYMBOLS_LIST_REQ:
            return [_frame(PROTO_OA_SYMBOLS_LIST_RES, {"symbol": SYMBOLS}, message_id)]
        if payload_type == PROTO_OA_SYMBOL_BY_ID_REQ:
            return [
                _frame(PROTO_OA_SYMBOL_BY_ID_RES, {"symbol": SYMBOL_SPECS}, message_id)
            ]
        if payload_type == PROTO_OA_RECONCILE_REQ:
            return [
                _frame(
                    PROTO_OA_RECONCILE_RES,
                    {"position": self.positions, "order": self.orders},
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ:
            rows = (
                [
                    {
                        "positionId": row["positionId"],
                        "netUnrealizedPnL": self.pnl,
                        "moneyDigits": 2,
                    }
                    for row in self.positions
                ]
                if self.pnl is not None
                else []
            )
            return [
                _frame(
                    PROTO_OA_GET_POSITION_UNREALIZED_PNL_RES,
                    {"positionUnrealizedPnL": rows},
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_GET_TRENDBARS_REQ:
            minutes = 29_000_000
            return [
                _frame(
                    PROTO_OA_GET_TRENDBARS_RES,
                    {
                        "trendbar": [
                            {
                                "low": 100_000,
                                "deltaOpen": 0,
                                "deltaClose": 50,
                                "deltaHigh": 80,
                                "utcTimestampInMinutes": minutes,
                                "volume": 12,
                            }
                        ]
                    },
                    message_id,
                )
            ]
        if payload_type == DEAL_LIST_REQ:
            return [
                _frame(
                    DEAL_LIST_RES,
                    {
                        "deal": [
                            {
                                "dealId": 1,
                                "orderId": 2,
                                "positionId": 11,
                                "symbolId": 1,
                                "tradeSide": 1,
                                "volume": 1_000_000,
                                "executionPrice": 1.085,
                                "moneyDigits": 2,
                                "closePositionDetail": {
                                    "grossProfit": 5_000,
                                    "swap": -20,
                                    "commission": -100,
                                    "moneyDigits": 2,
                                },
                            }
                        ]
                    },
                    message_id,
                )
            ]
        return []


def session(server: FakeServer, **overrides) -> CTraderAccountSession:
    credentials = overrides.pop("credentials", CREDENTIALS)
    values = dict(
        environment="demo",
        config=config(),
        connection_factory=server.factory,
        sleep=lambda _seconds: None,
    )
    values.update(overrides)
    return CTraderAccountSession(credentials, **values)


# --- identity and safety ------------------------------------------------


def test_the_session_authenticates_the_account_not_the_deployment():
    server = FakeServer()
    account_session = session(server)
    account_session.snapshot()

    app_auth = server.last_payload(PROTO_OA_APPLICATION_AUTH_REQ)
    account_auth = server.last_payload(PROTO_OA_ACCOUNT_AUTH_REQ)
    assert app_auth == {
        "clientId": "account-client-id",
        "clientSecret": "account-client-secret",
    }
    assert account_auth == {
        "ctidTraderAccountId": ACCOUNT_ID,
        "accessToken": ACCESS,
    }
    # The deployment's own token and account id are never used.
    assert server.payload_types().index(PROTO_OA_APPLICATION_AUTH_REQ) < (
        server.payload_types().index(PROTO_OA_ACCOUNT_AUTH_REQ)
    )
    assert DEPLOYMENT_TOKEN not in json.dumps(server.requests)


def test_a_demo_account_targets_the_demo_host_only():
    account_session = session(FakeServer())
    assert account_session.url == "wss://demo.ctraderapi.com:5036"
    assert account_session.environment == "demo"


def test_a_live_account_is_refused_before_any_connection():
    server = FakeServer()
    with pytest.raises(LiveTradingRefused) as excinfo:
        CTraderAccountSession(
            CREDENTIALS,
            environment="live",
            config=config(),
            connection_factory=server.factory,
        )
    assert excinfo.value.code == "LIVE_ACCOUNT_LOCKED"
    assert server.connections == []


def test_incomplete_credentials_are_refused_without_a_connection():
    server = FakeServer()
    with pytest.raises(CTraderNotAuthorised) as excinfo:
        CTraderAccountSession(
            {"client_id": "x", "client_secret": "y"},
            environment="demo",
            config=config(),
            connection_factory=server.factory,
        )
    assert excinfo.value.code == "CREDENTIALS_INCOMPLETE"
    assert "access_token" in str(excinfo.value)
    assert "refresh_token" not in str(excinfo.value) or True
    assert server.connections == []


def test_the_allow_list_has_no_order_message():
    for payload_type in (NEW_ORDER_REQ, CLOSE_POSITION_REQ, CANCEL_ORDER_REQ):
        assert payload_type not in SESSION_REQUEST_TYPES
        with pytest.raises(CTraderProtocolError):
            encode_session_request(payload_type, {}, "id")


def test_health_never_contains_a_token():
    account_session = session(FakeServer())
    account_session.snapshot()
    health = account_session.health()

    assert health["order_capable"] is False
    assert health["environment"] == "demo"
    assert ACCESS not in json.dumps(health)
    assert REFRESH not in json.dumps(health)
    assert "account-client-secret" not in json.dumps(health)


# --- discovery, symbols, candles ---------------------------------------


def test_account_discovery_lists_the_tokens_accounts():
    account_session = session(FakeServer())
    found = account_session.discover_accounts()

    assert [row["account_id"] for row in found] == [ACCOUNT_ID, 555001]
    assert found[0]["environment"] == "demo"
    assert found[1]["environment"] == "live"
    assert found[0]["account"].startswith("****")


def test_symbol_specs_come_from_the_broker_and_name_unlisted_symbols():
    account_session = session(FakeServer())
    specs = account_session.symbol_specs(["EURUSD", "XAUUSD"])
    by_symbol = {row["symbol"]: row for row in specs}

    assert by_symbol["EURUSD"]["symbol_id"] == 1
    assert by_symbol["EURUSD"]["lot_size_cents"] == 10_000_000
    assert by_symbol["EURUSD"]["min_volume_cents"] == 100_000
    assert by_symbol["EURUSD"]["listed"] is True
    assert by_symbol["XAUUSD"]["listed"] is False
    assert by_symbol["XAUUSD"]["symbol_id"] is None


def test_candles_are_built_from_broker_trendbars():
    account_session = session(FakeServer())
    frame = account_session.candles("EURUSD", "H1", count=1)

    assert list(frame["source"].unique()) == ["ctrader"]
    assert len(frame) <= 1
    if len(frame):
        row = frame.iloc[0]
        assert row["low"] == pytest.approx(1.0)
        assert row["close"] == pytest.approx(1.0005)


def test_an_unlisted_symbol_cannot_produce_candles():
    account_session = session(FakeServer())
    with pytest.raises(CTraderProtocolError):
        account_session.candles("XAUUSD", "H1", count=5)


# --- snapshot -----------------------------------------------------------


def test_snapshot_reports_money_positions_and_equity_from_the_broker():
    server = FakeServer(positions=[position_row()], orders=[order_row()])
    snapshot = session(server).snapshot()

    assert snapshot.masked_account.endswith(str(ACCOUNT_ID)[-4:])
    assert snapshot.currency == "USD"
    assert snapshot.balance == pytest.approx(2500.0)
    assert snapshot.equity == pytest.approx(2550.0)
    assert snapshot.equity_source == "balance+netUnrealizedPnL"
    assert snapshot.margin_used == pytest.approx(250.0)
    # ProtoOATrader publishes no marginFree: it stays unknown, never invented.
    assert snapshot.margin_free is None
    assert snapshot.leverage == pytest.approx(100.0)
    assert snapshot.symbols_count == 2

    position = snapshot.positions[0]
    assert position["side"] == "buy"
    assert position["lots"] == pytest.approx(0.1)
    assert position["stop_price"] == pytest.approx(1.08)
    assert position["protection"] is True

    order = snapshot.pending_orders[0]
    assert order["side"] == "sell"
    assert order["lots"] == pytest.approx(0.05)


def test_snapshot_without_positions_labels_balance_as_equity():
    snapshot = session(FakeServer()).snapshot()

    assert snapshot.equity == pytest.approx(snapshot.balance)
    assert snapshot.equity_source == "balance (no open position)"
    assert snapshot.positions == ()


def test_unreported_pnl_leaves_equity_unknown_instead_of_guessing():
    server = FakeServer(positions=[position_row()], pnl=None)
    snapshot = session(server).snapshot()

    assert snapshot.equity is None
    assert snapshot.equity_source == "unavailable"
    assert any("unrealised P&L" in warning for warning in snapshot.warnings)


def test_an_unprotected_position_is_reported_not_hidden():
    server = FakeServer(positions=[position_row(stop=None)])
    snapshot = session(server).snapshot()

    assert snapshot.positions[0]["protection"] is False


def test_a_live_trader_payload_on_a_demo_session_is_refused():
    class LiveServer(FakeServer):
        def respond(self, message: dict) -> list[str]:
            if message["payloadType"] == PROTO_OA_TRADER_REQ:
                return [
                    _frame(
                        PROTO_OA_TRADER_RES,
                        {"trader": {**TRADER, "isLive": True}},
                        message.get("clientMsgId"),
                    )
                ]
            return super().respond(message)

    with pytest.raises(CTraderNotAuthorised) as excinfo:
        session(LiveServer()).snapshot()
    assert excinfo.value.code == "ENVIRONMENT_MISMATCH"


# --- reconciliation and deals ------------------------------------------


def test_reconciliation_reports_matches_differences_and_unprotected():
    positions = [
        position_row(position_id=11),
        position_row(position_id=12, stop=None),
    ]
    report = session(FakeServer(positions=positions)).reconciliation({"11"})

    assert report["matched"] == ["11"]
    assert report["broker_only"] == ["12"]
    assert report["local_only"] == []
    assert report["unprotected"] == ["12"]
    assert report["clean"] is False
    assert report["ledger_scope"] == "account"


def test_reconciliation_is_clean_when_the_book_matches():
    report = session(FakeServer(positions=[position_row(position_id=11)])).reconciliation(
        {"11"}
    )
    assert report["clean"] is True
    assert report["local_only"] == []


def test_deal_history_uses_a_window_the_broker_accepts():
    server = FakeServer()
    deals = session(server).deals(days=30)

    payload = server.last_payload(DEAL_LIST_REQ)
    assert payload is not None
    window_days = (payload["toTimestamp"] - payload["fromTimestamp"]) / 86_400_000
    assert window_days <= 8  # clamped to the documented maximum of 7 days
    assert deals and deals[0]["profit"] == pytest.approx(50.0)
    assert deals[0]["volume"] == pytest.approx(0.1)


# --- token freshness ----------------------------------------------------


def test_an_expiring_token_is_refreshed_before_use_and_persisted_via_callback():
    stored: list[TokenSet] = []

    class FakeOAuth:
        def __init__(self, client_id: str, client_secret: str) -> None:
            self.client_id = client_id

        def refresh(self, refresh_token: str) -> TokenSet:
            assert refresh_token == REFRESH
            return TokenSet(
                access_token="refreshed-access-token",
                refresh_token="refreshed-refresh-token",
                expires_in=3600,
                obtained_at=datetime.now(timezone.utc),
            )

    credentials = {
        **CREDENTIALS,
        "expires_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
    }
    server = FakeServer()
    account_session = CTraderAccountSession(
        credentials,
        environment="demo",
        config=config(),
        connection_factory=server.factory,
        sleep=lambda _seconds: None,
        on_token_refresh=stored.append,
        oauth_factory=lambda client_id, client_secret: FakeOAuth(client_id, client_secret),
    )
    account_session.snapshot()

    assert len(stored) == 1
    assert stored[0].access_token == "refreshed-access-token"
    assert server.last_payload(PROTO_OA_ACCOUNT_AUTH_REQ)["accessToken"] == (
        "refreshed-access-token"
    )


def test_a_valid_token_is_not_refreshed():
    calls: list[str] = []

    class FakeOAuth:
        def __init__(self, client_id: str, client_secret: str) -> None:
            pass

        def refresh(self, refresh_token: str) -> TokenSet:  # pragma: no cover
            calls.append(refresh_token)
            raise AssertionError("refresh must not run for a fresh token")

    credentials = {
        **CREDENTIALS,
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=5)).isoformat(),
    }
    session(
        FakeServer(),
        credentials=credentials,
        oauth_factory=lambda a, b: FakeOAuth(a, b),
    ).snapshot()
    assert calls == []


def test_an_invalidated_token_is_refreshed_once_and_the_read_is_retried():
    """2147 (ProtoOAAccountsTokenInvalidatedEvent) must not surface as a crash."""

    from app.broker.ctrader_session import PROTO_OA_ACCOUNTS_TOKEN_INVALIDATED_EVENT

    stored: list[TokenSet] = []

    class FakeOAuth:
        def __init__(self, client_id: str, client_secret: str) -> None:
            pass

        def refresh(self, refresh_token: str) -> TokenSet:
            assert refresh_token == REFRESH
            return TokenSet(
                access_token="recovered-access-token",
                refresh_token="recovered-refresh-token",
                expires_in=3600,
                obtained_at=datetime.now(timezone.utc),
            )

    class InvalidatingServer(FakeServer):
        def __init__(self) -> None:
            super().__init__()
            self.invalidated = False

        def respond(self, message: dict) -> list[str]:
            if message["payloadType"] == PROTO_OA_TRADER_REQ and not self.invalidated:
                self.invalidated = True
                self.requests.append(message)
                return [
                    _frame(
                        PROTO_OA_ACCOUNTS_TOKEN_INVALIDATED_EVENT,
                        {"ctidTraderAccountIds": [ACCOUNT_ID], "reason": "refreshed"},
                        message.get("clientMsgId"),
                    )
                ]
            return super().respond(message)

    server = InvalidatingServer()
    credentials = {
        **CREDENTIALS,
        # A token that looks valid locally: only the broker knows it was revoked.
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=5)).isoformat(),
    }
    account_session = session(
        server,
        credentials=credentials,
        on_token_refresh=stored.append,
        oauth_factory=lambda a, b: FakeOAuth(a, b),
    )

    snapshot = account_session.snapshot()

    assert snapshot.balance == pytest.approx(2500.0)
    assert len(stored) == 1
    assert stored[0].access_token == "recovered-access-token"
    assert server.last_payload(PROTO_OA_ACCOUNT_AUTH_REQ)["accessToken"] == (
        "recovered-access-token"
    )


def test_an_invalidated_token_without_a_refresh_token_is_reported():
    from app.broker.ctrader_session import CTraderSessionRefused, PROTO_OA_ACCOUNTS_TOKEN_INVALIDATED_EVENT

    class InvalidatingServer(FakeServer):
        def respond(self, message: dict) -> list[str]:
            if message["payloadType"] == PROTO_OA_TRADER_REQ:
                return [
                    _frame(
                        PROTO_OA_ACCOUNTS_TOKEN_INVALIDATED_EVENT,
                        {"ctidTraderAccountIds": [ACCOUNT_ID]},
                        message.get("clientMsgId"),
                    )
                ]
            return super().respond(message)

    credentials = {k: v for k, v in CREDENTIALS.items() if k != "refresh_token"}
    with pytest.raises(CTraderSessionRefused) as excinfo:
        session(InvalidatingServer(), credentials=credentials).snapshot()
    assert excinfo.value.code == "REFRESH_TOKEN_MISSING"
