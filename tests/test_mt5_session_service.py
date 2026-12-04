"""MT5 reads through the gateway, one account at a time."""

from __future__ import annotations

import pytest

from app.accounts import AccountService
from app.accounts.session_service import AccountSessionService, SessionUnavailable
from app.config import Settings
from app.db.models import TrackedPosition


def settings(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        mt5_bridge_url="http://gateway.local:8765",
        mt5_bridge_token="token-value-1234567890",
        mt5_symbol_suffix=".r",
    )
    values.update(overrides)
    return Settings(**values)


class FakeGateway:
    base_url = "http://gateway.local:8765"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.started: dict[str, dict] = {}

    def _record(self, name: str, **kwargs) -> None:
        self.calls.append((name, kwargs))

    def start_session(self, account_id, **kwargs):
        self._record("start_session", account_id=account_id, **kwargs)
        self.started[account_id] = kwargs
        return {"account_id": account_id, "state": "RUNNING"}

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
        }

    def symbols(self, account_id):
        self._record("symbols", account_id=account_id)
        return [
            {
                "name": "EURUSD.r",
                "digits": 5,
                "volume_min": 0.01,
                "volume_max": 50.0,
                "volume_step": 0.01,
                "trade_stops_level": 10,
                "trade_allowed": True,
            }
        ]

    def candles(self, account_id, symbol, timeframe, count):
        self._record("candles", account_id=account_id)
        return [
            {
                "timestamp": "2026-01-01T00:00:00+00:00",
                "open": 1.1,
                "high": 1.11,
                "low": 1.09,
                "close": 1.105,
                "volume": 120,
            }
        ]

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
                "profit": 12.5,
                "commission": -1.0,
                "swap": -0.2,
            }
        ]

    def orders(self, account_id):
        self._record("orders", account_id=account_id)
        return [
            {
                "ticket": 777,
                "symbol": "EURUSD.r",
                "type": "limit",
                "side": "sell",
                "volume": 0.1,
                "price": 1.12,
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
                "time": 1767225600,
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
            "login_masked": "****4567",
        }

    def sessions(self):
        return {
            "sessions": 1,
            "accounts": [
                {"account_id": "the-account", "environment": "demo", "state": "RUNNING"}
            ],
        }


def _account(service: AccountService, *, name="MT5 demo", environment="demo") -> dict:
    return service.create_account(
        {"name": name, "broker": "mt5", "environment": environment}
    )


def _service_with(gateway: FakeGateway, config: Settings | None = None) -> AccountSessionService:
    return AccountSessionService(
        config=config or settings(), gateway_factory=lambda: gateway
    )


def test_snapshot_reads_the_account_through_the_gateway(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(
        account["id"],
        {"login": "1234567", "password": "demo-password", "server": "EGM Securities-Demo"},
    )
    gateway = FakeGateway()

    snapshot = _service_with(gateway).snapshot(account["id"])

    assert snapshot["broker"] == "mt5"
    assert snapshot["account"] == "****4567"
    assert snapshot["balance"] == 5000.0
    assert snapshot["equity"] == 5010.0
    assert snapshot["margin_used"] == 100.0
    assert snapshot["margin_free"] == 4910.0
    assert snapshot["positions_count"] == 1
    assert snapshot["pending_orders_count"] == 1
    assert snapshot["symbols_count"] == 1
    assert snapshot["environment"] == "demo"
    # The session was created with the account's own credentials.
    started = gateway.started[account["id"]]
    assert started["login"] == "1234567"
    assert started["environment"] == "demo"


def test_symbols_are_reported_with_and_without_the_suffix(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(
        account["id"], {"login": "1", "password": "p", "server": "EGM Securities-Demo"}
    )

    result = _service_with(FakeGateway()).symbols(
        account["id"], ["EURUSD", "XAUUSD"]
    )
    by_symbol = {row["symbol"]: row for row in result["symbols"]}

    assert by_symbol["EURUSD"]["listed"] is True
    assert by_symbol["EURUSD"]["broker_symbol"] == "EURUSD.r"
    assert by_symbol["EURUSD"]["min_volume"] == 0.01
    assert by_symbol["XAUUSD"]["listed"] is False
    assert result["listed"] == 1


def test_candles_are_labelled_as_broker_data(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(
        account["id"], {"login": "1", "password": "p", "server": "EGM Securities-Demo"}
    )

    payload = _service_with(FakeGateway()).candles(account["id"], "EURUSD", "H1", 10)

    assert payload["source"] == "mt5"
    assert payload["is_synthetic"] is False
    assert payload["count"] == 1
    assert payload["candles"][0]["close"] == 1.105


def test_positions_and_pending_orders_are_normalised(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(
        account["id"], {"login": "1", "password": "p", "server": "EGM Securities-Demo"}
    )

    payload = _service_with(FakeGateway()).positions(account["id"])

    position = payload["positions"][0]
    assert position["position_id"] == "555"
    assert position["side"] == "buy"
    assert position["protection"] is True
    assert payload["pending_orders"][0]["side"] == "sell"


def test_deals_mark_the_closing_leg(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(
        account["id"], {"login": "1", "password": "p", "server": "EGM Securities-Demo"}
    )

    payload = _service_with(FakeGateway()).deals(account["id"], 3)

    assert payload["days"] == 3
    assert payload["deals"][0]["closed"] is True
    assert payload["deals"][0]["profit"] == 20.0


def test_health_is_read_only_and_says_so(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(
        account["id"], {"login": "1", "password": "p", "server": "EGM Securities-Demo"}
    )

    health = _service_with(FakeGateway()).session_health(account["id"])

    assert health["broker"] == "mt5"
    assert health["state"] == "connected"
    assert health["order_capable"] is False
    assert health["login"] == "****4567"


def test_discovery_lists_the_gateway_sessions(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(
        account["id"], {"login": "1", "password": "p", "server": "EGM Securities-Demo"}
    )

    payload = _service_with(FakeGateway()).discover_accounts(account["id"])

    assert payload["discovered"][0]["account_id"] == "the-account"
    assert "gateway" in payload["note"]


def test_reconciliation_compares_broker_tickets(clean_db, session):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(
        account["id"], {"login": "1", "password": "p", "server": "EGM Securities-Demo"}
    )
    session.add(
        TrackedPosition(
            broker="mt5",
            position_id="555",
            symbol="EURUSD",
            side="buy",
            account_id=account["id"],
        )
    )
    session.commit()

    report = _service_with(FakeGateway()).reconciliation(account["id"])

    assert report["matched"] == ["555"]
    assert report["broker_only"] == []
    assert report["clean"] is True
    assert report["ledger_scope"] == "account"


def test_a_live_account_is_refused_before_the_gateway(clean_db):
    accounts = AccountService()
    account = _account(accounts, name="MT5 live", environment="live")
    accounts.set_credentials(
        account["id"],
        {"login": "1", "password": "p", "server": "EGM Securities-Live"},
        acknowledge_live=True,
    )
    gateway = FakeGateway()

    with pytest.raises(SessionUnavailable) as excinfo:
        _service_with(gateway).snapshot(account["id"])
    assert excinfo.value.code == "LIVE_ACCOUNT_LOCKED"
    assert gateway.started == {}


def test_missing_credentials_are_reported(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    with pytest.raises(SessionUnavailable) as excinfo:
        _service_with(FakeGateway()).snapshot(account["id"])
    assert excinfo.value.code == "CREDENTIALS_MISSING"


def test_an_unconfigured_gateway_is_named(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(
        account["id"], {"login": "1", "password": "p", "server": "EGM Securities-Demo"}
    )
    service = AccountSessionService(config=settings(mt5_bridge_url=""))

    with pytest.raises(SessionUnavailable) as excinfo:
        service.snapshot(account["id"])
    assert excinfo.value.code == "MT5_GATEWAY_NOT_CONFIGURED"


def test_incomplete_credentials_are_named(clean_db):
    accounts = AccountService()
    account = _account(accounts)
    accounts.set_credentials(account["id"], {"login": "1"})

    with pytest.raises(SessionUnavailable) as excinfo:
        _service_with(FakeGateway()).snapshot(account["id"])
    assert excinfo.value.code == "CREDENTIALS_INCOMPLETE"
    assert "password" in str(excinfo.value)
