"""Per-account verification: real snapshot, honest failure, locked live."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.accounts import AccountService
from app.accounts.verification import (
    CTraderVerifier,
    MT5Verifier,
    VerificationResult,
    default_verifier_factory,
)
from app.broker.ctrader_session import AccountSnapshot
from app.db.models import SettingsAudit


class FakeSession:
    def __init__(self, snapshot=None, error: Exception | None = None) -> None:
        self._snapshot = snapshot if snapshot is not None else _snapshot()
        self._error = error
        self.closed = False

    def snapshot(self) -> AccountSnapshot:
        if self._error is not None:
            raise self._error
        return self._snapshot

    def close(self) -> None:
        self.closed = True


def _snapshot(**overrides) -> AccountSnapshot:
    values = dict(
        account_id=123456,
        environment="demo",
        broker="Acme FX",
        currency="USD",
        balance=1_000.0,
        equity=1_010.0,
        equity_source="balance+netUnrealizedPnL",
        margin_used=100.0,
        margin_free=None,
        leverage=100.0,
        money_digits=2,
        positions=({"position_id": "1", "protection": True},),
        pending_orders=(),
        symbols_count=7,
        warnings=("a warning",),
    )
    values.update(overrides)
    return AccountSnapshot(**values)


def _account(**overrides) -> dict:
    values = {
        "id": "account-uuid",
        "name": "Demo one",
        "broker": "ctrader",
        "environment": "demo",
        "symbols": ["EURUSD"],
    }
    values.update(overrides)
    return values


CREDS = {
    "client_id": "cid",
    "client_secret": "csecret",
    "access_token": "atoken",
    "refresh_token": "rtoken",
    "account_id": "123456",
}


# --- the verifiers ------------------------------------------------------ 


def test_ctrader_verifier_reads_a_real_snapshot_and_closes_the_session():
    session = FakeSession()
    verifier = CTraderVerifier(session_factory=lambda creds, **kw: session)

    result = verifier.verify(_account(), CREDS)

    assert result.verified is True
    assert result.status == "verified"
    assert result.code == "VERIFIED"
    assert result.snapshot["balance"] == 1000.0
    assert result.snapshot["account"].startswith("****")
    assert result.warnings == ("a warning",)
    assert session.closed is True


def test_ctrader_verifier_reports_a_failure_without_claiming_verification():
    class Boom(RuntimeError):
        code = "BROKER_TIMEOUT"

    session = FakeSession(error=Boom("the proxy did not answer"))
    verifier = CTraderVerifier(session_factory=lambda creds, **kw: session)

    result = verifier.verify(_account(), CREDS)

    assert result.verified is False
    assert result.status == "failed"
    assert result.code == "BROKER_TIMEOUT"
    assert result.snapshot is None
    assert session.closed is True


def test_ctrader_verifier_refuses_live_accounts_before_connecting():
    called: list[dict] = []

    def factory(creds, **kwargs):  # pragma: no cover - must not run
        called.append(kwargs)
        return FakeSession()

    verifier = CTraderVerifier(session_factory=factory)
    result = verifier.verify(_account(environment="live"), CREDS)

    assert result.verified is False
    assert result.status == "locked"
    assert result.code == "LIVE_ACCOUNT_LOCKED"
    assert result.attempted is False
    assert called == []


class FakeGateway:
    """Minimal gateway client for the verifier."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.started: dict = {}

    def _raise(self) -> None:
        if self.fail is not None:
            raise self.fail

    def start_session(self, account_id, **kwargs):
        self._raise()
        self.started[account_id] = kwargs
        return {"state": "RUNNING"}

    def account(self, account_id):
        self._raise()
        return {
            "login": 7654321,
            "balance": 2500.0,
            "equity": 2525.0,
            "margin": 50.0,
            "margin_free": 2450.0,
            "leverage": 200.0,
            "currency": "KES",
        }

    def positions(self, account_id):
        return [
            {
                "ticket": 11,
                "symbol": "EURUSD",
                "volume": 0.1,
                "price_open": 1.1,
                "sl": 1.09,
                "tp": 0.0,
            }
        ]

    def orders(self, account_id):
        return []

    def symbols(self, account_id):
        return [{"name": "EURUSD"}]


def _mt5_settings(**overrides):
    from app.config import Settings

    values = dict(
        _env_file=None,
        mt5_bridge_url="http://gateway.local:8765",
        mt5_bridge_token="token-value-1234567890",
    )
    values.update(overrides)
    return Settings(**values)


def test_mt5_verifier_reports_an_unconfigured_gateway():
    verifier = MT5Verifier(config=_mt5_settings(mt5_bridge_url=""))
    result = verifier.verify(
        _account(broker="mt5"),
        {"login": "1", "password": "p", "server": "EGM Securities-Demo"},
    )

    assert result.verified is False
    assert result.status == "unsupported"
    assert result.code == "MT5_GATEWAY_NOT_CONFIGURED"
    assert result.attempted is False


def test_mt5_verifier_reads_a_real_snapshot_through_the_gateway():
    gateway = FakeGateway()
    verifier = MT5Verifier(
        config=_mt5_settings(), client_factory=lambda cfg: gateway
    )

    result = verifier.verify(
        _account(broker="mt5", id="mt5-account"),
        {"login": "7654321", "password": "p", "server": "EGM Securities-Demo"},
    )

    assert result.verified is True
    assert result.code == "VERIFIED"
    assert result.snapshot["balance"] == 2500.0
    assert result.snapshot["equity"] == 2525.0
    assert result.snapshot["currency"] == "KES"
    assert result.snapshot["account"] == "****4321"
    assert result.snapshot["positions_count"] == 1
    assert gateway.started["mt5-account"]["password"] == "p"


def test_mt5_verifier_reports_a_gateway_refusal():
    from app.broker.errors import BrokerRejected

    gateway = FakeGateway(fail=BrokerRejected("the terminal refused", code="ACCOUNT_MISMATCH"))
    verifier = MT5Verifier(config=_mt5_settings(), client_factory=lambda cfg: gateway)

    result = verifier.verify(
        _account(broker="mt5"),
        {"login": "1", "password": "p", "server": "EGM Securities-Demo"},
    )

    assert result.verified is False
    assert result.status == "failed"
    assert result.code == "ACCOUNT_MISMATCH"


def test_mt5_verifier_refuses_live_before_contacting_the_gateway():
    called: list = []
    verifier = MT5Verifier(
        config=_mt5_settings(), client_factory=lambda cfg: called.append(cfg)
    )
    result = verifier.verify(_account(broker="mt5", environment="live"), CREDS)

    assert result.status == "locked"
    assert result.code == "LIVE_ACCOUNT_LOCKED"
    assert result.attempted is False
    assert called == []


def test_mt5_verifier_reports_incomplete_credentials():
    verifier = MT5Verifier(config=_mt5_settings(), client_factory=lambda cfg: FakeGateway())
    result = verifier.verify(_account(broker="mt5"), {"login": "1"})

    assert result.verified is False
    assert result.code == "CREDENTIALS_INCOMPLETE"
    assert result.attempted is False
    assert "password" in result.detail


def test_default_factory_maps_each_broker():
    assert isinstance(default_verifier_factory("ctrader"), CTraderVerifier)
    assert isinstance(default_verifier_factory("MT5"), MT5Verifier)
    assert default_verifier_factory("unknown") is None


# --- service integration -----------------------------------------------


def _service_with_verifier(result: VerificationResult) -> AccountService:
    class FakeVerifier:
        def verify(self, account, credentials):
            return result

    return AccountService(verifier_factory=lambda broker: FakeVerifier())


def _verified_result(**overrides) -> VerificationResult:
    snapshot = _snapshot().to_dict()
    values = dict(
        broker="ctrader",
        environment="demo",
        verified=True,
        code="VERIFIED",
        detail="cTrader demo session verified for ****3456",
        attempted=True,
        snapshot=snapshot,
    )
    values.update(overrides)
    return VerificationResult(**values)


def test_service_persists_the_observed_snapshot(clean_db, session):
    service = AccountService()
    account = service.create_account(
        {"name": "Verified one", "broker": "ctrader", "environment": "demo"}
    )
    service.set_credentials(
        account["id"],
        {"client_id": "cid", "client_secret": "sec", "access_token": "tok", "account_id": "123456"},
    )

    verifying = _service_with_verifier(_verified_result())
    result = verifying.verify_connection(account["id"])

    assert result["verified"] is True
    assert result["status"] == "verified"
    stored = verifying.get_account(account["id"])
    assert stored["status"] == "verified"
    assert stored["last_balance"] == 1000.0
    assert stored["last_equity"] == 1010.0
    assert stored["last_margin_used"] == 100.0
    assert stored["last_snapshot_at"] is not None
    assert "equity source" in stored["last_snapshot_note"]
    assert stored["leverage"] == 100.0
    assert stored["currency"] == "USD"
    # The account number is stored but only ever shown masked.
    assert stored["account"] == "****3456"
    assert stored["account"] != "123456"


def test_service_keeps_a_failure_honest(clean_db, session):
    service = AccountService()
    account = service.create_account(
        {"name": "Failing one", "broker": "ctrader", "environment": "demo"}
    )
    service.set_credentials(
        account["id"], {"client_id": "cid", "client_secret": "sec", "access_token": "tok"}
    )
    failure = VerificationResult(
        broker="ctrader",
        environment="demo",
        verified=False,
        code="INVALID_REQUEST",
        detail="the access token was refused",
    )

    result = _service_with_verifier(failure).verify_connection(account["id"])

    assert result["verified"] is False
    stored = service.get_account(account["id"])
    assert stored["status"] == "verification_pending"
    assert "INVALID_REQUEST" in stored["verification_detail"]
    assert stored["last_balance"] is None
    assert stored["last_snapshot_at"] is None


def test_missing_credentials_do_not_reach_a_verifier(clean_db):
    service = AccountService()
    account = service.create_account(
        {"name": "No credentials", "broker": "ctrader", "environment": "demo"}
    )

    result = service.verify_connection(account["id"])

    assert result["verified"] is False
    assert result["code"] == "CREDENTIALS_MISSING"
    assert result["attempted"] is False


def test_verification_is_audited(clean_db, session):
    service = AccountService()
    account = service.create_account(
        {"name": "Audited", "broker": "ctrader", "environment": "demo"}
    )
    service.set_credentials(
        account["id"], {"client_id": "cid", "client_secret": "sec", "access_token": "tok"}
    )
    before = len(session.execute(select(SettingsAudit.id)).all())

    _service_with_verifier(_verified_result()).verify_connection(account["id"])

    rows = session.execute(
        select(SettingsAudit).where(SettingsAudit.setting == f"account:{account['id']}")
    ).scalars().all()
    assert len(session.execute(select(SettingsAudit.id)).all()) > before
    assert any("account.verify" in row.detail for row in rows)
    assert all("atoken" not in str(row.new_value) for row in rows)


def test_api_verification_returns_the_snapshot(clean_db, client, monkeypatch):
    from app.accounts import verification as verification_module

    class FakeVerifier:
        def verify(self, account, credentials):
            return _verified_result()

    monkeypatch.setattr(
        "app.accounts.service.default_verifier_factory", lambda broker: FakeVerifier()
    )

    created = client.post(
        "/api/accounts",
        json={
            "name": "API verified",
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": "paper",
        },
    ).json()
    client.put(
        f"/api/accounts/{created['id']}/credentials",
        json={
            "credentials": {
                "client_id": "client-id-value-123",
                "client_secret": "client-secret-VALUE-456",
                "access_token": "access-token-VALUE-789",
                "account_id": "123456",
            }
        },
    )

    response = client.post(f"/api/accounts/{created['id']}/verification")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verified"] is True
    assert body["snapshot"]["balance"] == 1000.0
    assert "access-token-VALUE-789" not in response.text
    assert "client-secret-VALUE-456" not in response.text

    detail = client.get(f"/api/accounts/{created['id']}").json()
    assert detail["last_equity"] == 1010.0
    assert detail["status"] == "verified"


def test_service_persists_an_mt5_snapshot(clean_db):
    gateway = FakeGateway()
    service = AccountService()
    account = service.create_account(
        {
            "name": "MT5 verified",
            "broker": "mt5",
            "environment": "demo",
            "symbols": ["EURUSD"],
        }
    )
    service.set_credentials(
        account["id"],
        {"login": "7654321", "password": "p", "server": "EGM Securities-Demo"},
    )

    verifying = AccountService(
        verifier_factory=lambda broker: MT5Verifier(
            config=_mt5_settings(), client_factory=lambda cfg: gateway
        )
    )
    result = verifying.verify_connection(account["id"])

    assert result["verified"] is True
    stored = verifying.get_account(account["id"])
    assert stored["status"] == "verified"
    assert stored["account"] == "****4321"
    assert stored["account"] != "7654321"
    assert stored["last_balance"] == 2500.0
    assert stored["last_equity"] == 2525.0
    assert stored["currency"] == "KES"
    assert stored["leverage"] == 200.0
    assert "mt5" in stored["last_snapshot_note"]
