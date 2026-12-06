"""Multi-account registry: isolation, encryption, live authorisation, engines."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.accounts import (
    AccountConflict,
    AccountNotFound,
    AccountService,
    AccountValidationError,
    CredentialUnavailable,
    EngineActive,
    LiveAuthorisationRefused,
)
from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE, Settings
from app.db.models import AccountCredential, BrokerConnection, TradingAccount


def _service(**overrides) -> AccountService:
    config = Settings(**overrides) if overrides else None
    return AccountService(config=config)


def _demo_account(service: AccountService, name: str = "ctrader demo one", **extra) -> dict:
    payload = {
        "name": name,
        "broker": "ctrader",
        "environment": "demo",
        "currency": "USD",
        "execution_mode": "paper",
        "symbols": ["EURUSD", "GBPUSD"],
        "timeframes": ["H1"],
    }
    payload.update(extra)
    return service.create_account(payload)


def test_create_account_assigns_a_uuid_and_defaults(clean_db):
    service = _service()
    account = _demo_account(service)

    assert len(account["id"]) == 36
    assert account["broker"] == "ctrader"
    assert account["environment"] == "demo"
    assert account["execution_mode"] == "paper"
    assert account["credentials"]["present"] is False
    assert account["live_trading_authorised"] is False
    assert account["live_authorisation_state"] == "not_requested"
    assert account["account"] == ""


def test_duplicate_names_are_refused_within_a_scope_only(clean_db):
    service = _service()
    _demo_account(service, "Shared name")

    with pytest.raises(AccountConflict):
        _demo_account(service, "Shared name")

    other = service.create_account(
        {
            "name": "Shared name",
            "broker": "mt5",
            "environment": "demo",
        },
        owner_scope="second-tenant",
    )
    assert other["owner_scope"] == "second-tenant"
    assert len(service.list_accounts()) == 1
    assert len(service.list_accounts(owner_scope="second-tenant")) == 1


def test_broker_and_environment_are_separate_identities(clean_db):
    service = _service()
    ctrader = _demo_account(service, "cTrader demo")
    mt5 = service.create_account(
        {
            "name": "MT5 demo",
            "broker": "mt5",
            "environment": "demo",
            "execution_mode": "paper",
        }
    )
    live = service.create_account(
        {
            "name": "MT5 live",
            "broker": "mt5",
            "environment": "live",
            "currency": "KES",
            "execution_mode": "paper",
        }
    )

    assert ctrader["broker_connection_id"] != mt5["broker_connection_id"]
    assert live["broker_connection_id"] != mt5["broker_connection_id"]
    summary = service.summary()
    assert summary["accounts"] == 3
    assert summary["demo_accounts"] == 2
    assert summary["live_accounts"] == 1
    assert summary["currencies"] == ["KES", "USD"]


def test_a_connection_cannot_be_reused_for_another_environment(clean_db):
    service = _service()
    demo = _demo_account(service)

    with pytest.raises(AccountValidationError) as excinfo:
        service.create_account(
            {
                "name": "Mismatched",
                "broker": "ctrader",
                "environment": "live",
                "broker_connection_id": demo["broker_connection_id"],
            }
        )
    assert excinfo.value.code == "ACCOUNT_INVALID"


def test_execution_modes_are_environment_bound(clean_db):
    service = _service()
    with pytest.raises(AccountValidationError):
        _demo_account(service, "Bad demo", execution_mode="live")

    with pytest.raises(AccountValidationError):
        service.create_account(
            {
                "name": "Bad live",
                "broker": "ctrader",
                "environment": "live",
                "execution_mode": "demo",
            }
        )


def test_live_execution_mode_needs_authorisation(clean_db):
    service = _service()
    with pytest.raises(LiveAuthorisationRefused):
        service.create_account(
            {
                "name": "Live wants live",
                "broker": "mt5",
                "environment": "live",
                "execution_mode": "live",
            }
        )


def test_identity_fields_are_immutable(clean_db):
    service = _service()
    account = _demo_account(service)

    for field, value in (
        ("broker", "mt5"),
        ("environment", "live"),
        ("live_trading_authorised", True),
        ("owner_scope", "other"),
    ):
        with pytest.raises(AccountValidationError) as excinfo:
            service.update_account(account["id"], {field: value})
        assert excinfo.value.code == "IMMUTABLE_FIELD"


def test_update_changes_operational_fields_and_disabling_stops_execution(clean_db):
    service = _service()
    account = _demo_account(service)

    updated = service.update_account(
        account["id"],
        {"risk_profile": "conservative", "symbols": ["USDJPY"], "is_enabled": False},
    )
    assert updated["risk_profile"] == "conservative"
    assert updated["symbols"] == ["USDJPY"]
    assert updated["is_enabled"] is False
    assert updated["execution_mode"] == "disabled"
    assert updated["status"] == "disabled"


def test_accounts_are_invisible_outside_their_owner_scope(clean_db):
    service = _service()
    account = _demo_account(service)

    with pytest.raises(AccountNotFound):
        service.get_account(account["id"], owner_scope="another-tenant")
    assert service.list_accounts(owner_scope="another-tenant") == []
    with pytest.raises(AccountNotFound):
        service.update_account(
            account["id"], {"name": "Stolen"}, owner_scope="another-tenant"
        )


def test_unknown_account_is_not_found(clean_db):
    with pytest.raises(AccountNotFound):
        _service().get_account("00000000-0000-0000-0000-000000000000")


def test_credentials_are_stored_encrypted_and_never_returned(clean_db, session):
    service = _service()
    account = _demo_account(service)
    secret = "ctrader-client-secret-value"

    result = service.set_credentials(
        account["id"],
        {"client_id": "client-123", "client_secret": secret, "access_token": "token-abcdef"},
    )
    assert result["credentials"]["present"] is True
    assert sorted(result["credentials"]["fields"]) == ["access_token", "client_id", "client_secret"]
    assert result["credentials"]["hint"].startswith("****")
    assert secret not in str(result)

    row = session.execute(
        select(AccountCredential).where(AccountCredential.account_id == account["id"])
    ).scalars().one()
    assert row.ciphertext.startswith("mgc1:")
    assert secret not in row.ciphertext
    assert "client_secret" in (row.fields or [])

    # The API view carries no value, only names and a hint.
    public = service.get_account(account["id"])
    assert secret not in str(public)


def test_credentials_roundtrip_through_the_cipher(clean_db):
    service = _service()
    account = _demo_account(service)
    service.set_credentials(account["id"], {"client_id": "1234", "access_token": "pw-5678"})

    assert service.get_credentials(account["id"]) == {"client_id": "1234", "access_token": "pw-5678"}


def test_unknown_credential_fields_are_rejected(clean_db):
    service = _service()
    account = _demo_account(service)

    with pytest.raises(AccountValidationError) as excinfo:
        service.set_credentials(account["id"], {"passwrod": "typo"})
    assert excinfo.value.code == "CREDENTIAL_FIELD_UNKNOWN"


def test_live_account_credentials_need_an_explicit_acknowledgement(clean_db):
    service = _service()
    account = service.create_account(
        {
            "name": "Live one",
            "broker": "mt5",
            "environment": "live",
            "currency": "KES",
        }
    )
    with pytest.raises(AccountValidationError) as excinfo:
        service.set_credentials(account["id"], {"login": "1", "password": "x", "server": "s"})
    assert excinfo.value.code == "LIVE_ACKNOWLEDGEMENT_REQUIRED"

    stored = service.set_credentials(
        account["id"],
        {"login": "1", "password": "x", "server": "s"},
        acknowledge_live=True,
    )
    assert stored["credentials"]["present"] is True


def test_credential_storage_fails_closed_without_a_key(clean_db):
    service = _service(credential_encryption_key="", credential_encryption_key_previous="")
    account = _demo_account(service)

    with pytest.raises(CredentialUnavailable) as excinfo:
        service.set_credentials(account["id"], {"password": "x"})
    assert excinfo.value.code == "CREDENTIAL_KEY_MISSING"


def test_verification_states_what_it_did_and_never_claims_a_session(clean_db):
    service = _service()
    account = _demo_account(service)

    without = service.verify_connection(account["id"])
    assert without["attempted"] is False
    assert without["verified"] is False
    assert without["code"] == "CREDENTIALS_MISSING"

    # A partial credential set cannot start a session.  Since M2 the refusal is
    # specific about *which* field is missing; a complete set is exercised in
    # tests/test_account_verification.py against a scripted broker session.
    service.set_credentials(account["id"], {"client_id": "a", "access_token": "b"})
    result = service.verify_connection(account["id"])
    assert result["verified"] is False
    assert result["code"] == "CREDENTIALS_INCOMPLETE"
    # The application identity may come from the deployment, but the account id
    # must belong to the account itself, so that is always required here.
    assert "account_id" in result["detail"]
    assert service.get_account(account["id"])["status"] != "verified"


def test_live_authorisation_request_is_recorded_but_cannot_activate(clean_db):
    service = _service()
    account = service.create_account(
        {
            "name": "Live authorisation",
            "broker": "ctrader",
            "environment": "live",
            "execution_mode": "paper",
        }
    )

    with pytest.raises(AccountValidationError) as excinfo:
        service.request_live_authorisation(account["id"], acknowledgement="I agree")
    assert excinfo.value.code == "ACKNOWLEDGEMENT_MISMATCH"

    result = service.request_live_authorisation(
        account["id"], acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE, actor="tester"
    )
    assert result["state"] == "requested"
    assert result["activated"] is False
    assert result["code"] == "LIVE_TRADING_DISABLED_BY_DEPLOYMENT"

    stored = service.get_account(account["id"])
    assert stored["live_authorisation_state"] == "requested"
    assert stored["live_trading_authorised"] is False
    assert stored["execution_mode"] == "paper"


def test_demo_accounts_cannot_request_live_authorisation(clean_db):
    service = _service()
    account = _demo_account(service)
    with pytest.raises(AccountValidationError) as excinfo:
        service.request_live_authorisation(
            account["id"], acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE
        )
    assert excinfo.value.code == "ENVIRONMENT_MISMATCH"


def test_revocation_disables_live_execution_mode(clean_db, session):
    service = _service()
    account = service.create_account(
        {
            "name": "Revoke me",
            "broker": "mt5",
            "environment": "live",
            "execution_mode": "paper",
        }
    )
    row = session.get(TradingAccount, account["id"])
    row.execution_mode = "live"
    row.live_trading_authorised = True
    session.commit()

    result = service.revoke_live_authorisation(account["id"])
    assert result["authorised"] is False
    assert result["was_authorised"] is True
    assert service.get_account(account["id"])["execution_mode"] == "disabled"


def test_engine_registration_is_unique_and_idempotent(clean_db, session):
    service = _service()
    account = _demo_account(service)

    first = service.register_engine(account["id"])
    assert first["created"] is True
    assert first["state"] == "STOPPED"
    assert first["strategy_key"] == "ema_trend"

    second = service.register_engine(account["id"])
    assert second["created"] is False
    assert second["engine_id"] == first["engine_id"]
    assert len(service.list_engines()) == 1


def test_a_running_engine_blocks_account_retirement(clean_db, session):
    from app.db.models import TradingEngineRecord

    service = _service()
    account = _demo_account(service)
    engine = service.register_engine(account["id"])
    row = session.get(TradingEngineRecord, engine["engine_id"])
    row.state = "RUNNING"
    session.commit()

    with pytest.raises(EngineActive):
        service.delete_account(account["id"], confirm=account["name"])


def test_retirement_requires_the_name_and_destroys_secrets(clean_db, session):
    service = _service()
    account = _demo_account(service)
    service.set_credentials(account["id"], {"client_id": "a", "access_token": "b"})

    with pytest.raises(AccountValidationError) as excinfo:
        service.delete_account(account["id"], confirm="wrong name")
    assert excinfo.value.code == "CONFIRMATION_REQUIRED"

    result = service.delete_account(account["id"], confirm=account["name"])
    assert result["deleted"] is True
    assert result["credentials_destroyed"] is True
    assert result["positions_unchanged"] is True

    stored = session.execute(
        select(AccountCredential).where(AccountCredential.account_id == account["id"])
    ).scalars().first()
    assert stored is None
    with pytest.raises(AccountNotFound):
        service.get_account(account["id"])


def test_connections_cannot_be_deleted_while_in_use(clean_db):
    service = _service()
    account = _demo_account(service)

    with pytest.raises(AccountConflict):
        service.delete_connection(account["broker_connection_id"])

    service.delete_account(account["id"], confirm=account["name"])
    # A retired account still references its endpoint, so history keeps
    # resolving and the connection is not hard-deleted underneath it.
    with pytest.raises(AccountConflict) as excinfo:
        service.delete_connection(account["broker_connection_id"])
    assert excinfo.value.code == "CONNECTION_IN_USE"


# --- HTTP surface ---------------------------------------------------------


def _create_via_api(client, name: str = "API demo") -> dict:
    response = client.post(
        "/api/accounts",
        json={
            "name": name,
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": "paper",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_api_create_list_and_read_account(client):
    created = _create_via_api(client)
    listing = client.get("/api/accounts").json()

    assert listing["count"] == 1
    assert listing["summary"]["demo_accounts"] == 1
    assert listing["accounts"][0]["id"] == created["id"]
    assert client.get(f"/api/accounts/{created['id']}").json()["name"] == "API demo"
    assert client.get("/api/accounts/does-not-exist").status_code == 404


def test_api_credentials_are_write_only(client):
    created = _create_via_api(client)
    secret = "super-secret-client-value"

    response = client.put(
        f"/api/accounts/{created['id']}/credentials",
        json={"credentials": {"client_id": "abc", "client_secret": secret}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert secret not in response.text
    assert body["credentials"]["present"] is True

    detail = client.get(f"/api/accounts/{created['id']}").text
    assert secret not in detail
    assert "client_secret" in detail


def test_api_live_authorisation_is_accepted_but_not_activated(client):
    created = client.post(
        "/api/accounts",
        json={
            "name": "Live API",
            "broker": "ctrader",
            "environment": "live",
            "execution_mode": "paper",
        },
    ).json()

    response = client.post(
        f"/api/accounts/{created['id']}/authorisation",
        json={"acknowledgement": LIVE_ACKNOWLEDGEMENT_PHRASE},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["activated"] is False
    assert body["state"] == "requested"


def test_api_reports_engine_registration(client):
    """Creation now registers the engine, and the explicit route stays idempotent.

    The engine record is part of *creating* an account (see
    ``routes_accounts.create_account``), so a second POST is a 200 that changes
    nothing rather than the 201 that used to mean "first registration".
    """

    created = _create_via_api(client)
    assert created["engine_registered_on_create"] is True
    assert created["engine"] is not None
    assert created["engine"]["state"] == "STOPPED"

    first = client.post(f"/api/accounts/{created['id']}/engine")
    second = client.post(f"/api/accounts/{created['id']}/engine")

    assert first.status_code == 200
    assert second.status_code == 200
    engine = client.get(f"/api/accounts/{created['id']}/engine").json()
    assert engine["state"] == "STOPPED"
    assert client.get("/api/accounts/engines").json()["count"] == 1


def test_api_requires_the_key_when_authentication_is_on(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", type(settings.api_key)("k" * 32))

    assert client.get("/api/accounts").status_code == 401
    ok = client.get("/api/accounts", headers={"X-API-Key": "k" * 32})
    assert ok.status_code == 200


def test_the_account_list_reports_each_accounts_engine(clean_db):
    """The registry table and the bring-up checklist both read the *list* payload.

    The list used to omit ``engine`` entirely, so every row read "NO ENGINE" while
    the engine record existed, and an operator was told to register one they
    already had. One account with an engine and one without, so a join that
    silently drops or duplicates rows is caught too.
    """

    service = _service()
    with_engine = _demo_account(service, name="with engine")
    without = _demo_account(service, name="without engine", symbols=["EURUSD"])
    service.register_engine(with_engine["id"])

    listed = {row["name"]: row for row in service.list_accounts()}

    assert len(listed) == 2
    assert listed["with engine"]["engine"]["state"] == "STOPPED"
    assert listed["with engine"]["engine"]["account_id"] == with_engine["id"]
    assert listed["without engine"]["engine"] is None
    assert listed["without engine"]["id"] == without["id"]
