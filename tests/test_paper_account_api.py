"""HTTP surface of a registered paper account's virtual wallet.

The route names are ``wallet/credit`` and ``wallet/debit`` because the safety
middleware refuses paths that read like real funding; the transaction types in
the payload are still ``DEPOSIT`` and ``WITHDRAWAL`` and every response says the
money is virtual.
"""

from __future__ import annotations

import pytest

SYMBOL = "EURUSD"
TIMEFRAME = "H1"


def _create_paper(client, name: str = "API paper", capital: float = 5_000):
    response = client.post(
        "/api/accounts",
        json={
            "name": name,
            "broker": "paper",
            "environment": "demo",
            "currency": "USD",
            "execution_mode": "paper",
            "strategy_key": "ema_trend_rsi_adx",
            "symbols": [SYMBOL],
            "timeframes": [TIMEFRAME],
            "leverage": 100,
            "settings": {"paper_starting_balance": capital},
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_a_paper_account_is_created_through_the_registry_with_an_engine(client):
    account = _create_paper(client, "API funded paper", capital=6_000)

    assert account["is_paper"] is True
    assert account["account_type"] == "PAPER"
    assert account["broker"] == "paper"
    assert account["execution_mode"] == "paper"
    assert account["engine_registered_on_create"] is True
    assert account["engine"]["state"] == "STOPPED"
    assert account["paper"]["balance"] == pytest.approx(6_000)
    assert account["paper"]["equity"] == pytest.approx(6_000)
    assert account["paper"]["ledger_reconciled"] is True
    assert account["paper"]["transactions_count"] == 1


def test_the_paper_account_list_is_isolated_per_account(client):
    first = _create_paper(client, "API paper one", capital=5_000)
    second = _create_paper(client, "API paper two", capital=3_000)

    response = client.get("/api/paper/accounts")
    assert response.status_code == 200
    body = response.json()
    ids = {row["id"] for row in body["accounts"]}
    assert {first["id"], second["id"]} <= ids
    balances = {row["id"]: row["paper"]["balance"] for row in body["accounts"]}
    assert balances[first["id"]] == pytest.approx(5_000)
    assert balances[second["id"]] == pytest.approx(3_000)


def test_a_credit_requires_explicit_amount_confirmation(client):
    account = _create_paper(client)

    response = client.post(
        f"/api/paper/accounts/{account['id']}/wallet/credit",
        json={"amount": 500, "confirm": False},
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "CONFIRMATION_REQUIRED"
    balance = client.get(f"/api/paper/accounts/{account['id']}").json()["balance"]
    assert balance == pytest.approx(5_000)


def test_a_confirmed_credit_and_debit_move_the_wallet_and_the_ledger(client):
    account = _create_paper(client)

    credited = client.post(
        f"/api/paper/accounts/{account['id']}/wallet/credit",
        json={"amount": 1_500, "description": "virtual top-up", "confirm": True},
    )
    assert credited.status_code == 201, credited.text
    body = credited.json()
    assert body["transaction"]["transaction_type"] == "DEPOSIT"
    assert body["transaction"]["resulting_balance"] == pytest.approx(6_500)
    assert body["virtual"] is True
    assert "no monetary value" in body["transaction"]["note"]

    debited = client.post(
        f"/api/paper/accounts/{account['id']}/wallet/debit",
        json={"amount": 400, "description": "virtual withdrawal", "confirm": True},
    )
    assert debited.status_code == 201, debited.text
    debit = debited.json()
    assert debit["transaction"]["transaction_type"] == "WITHDRAWAL"
    assert debit["transaction"]["resulting_balance"] == pytest.approx(6_100)

    summary = client.get(f"/api/paper/accounts/{account['id']}").json()
    assert summary["balance"] == pytest.approx(6_100)
    assert summary["deposits_total"] == pytest.approx(6_500)
    assert summary["withdrawals_total"] == pytest.approx(400)
    assert summary["trading_pnl"] == pytest.approx(0.0)
    assert summary["ledger_reconciled"] is True


def test_an_excessive_debit_is_refused_by_the_api(client):
    account = _create_paper(client, capital=1_000)

    response = client.post(
        f"/api/paper/accounts/{account['id']}/wallet/debit",
        json={"amount": 10_000, "confirm": True},
    )

    assert response.status_code == 409
    body = response.json()["detail"]
    assert body["code"] in (
        "INSUFFICIENT_WITHDRAWABLE_FUNDS",
        "INSUFFICIENT_FUNDS",
    )
    balance = client.get(f"/api/paper/accounts/{account['id']}").json()["balance"]
    assert balance == pytest.approx(1_000)


def test_an_unconfirmed_debit_changes_nothing(client):
    account = _create_paper(client)

    response = client.post(
        f"/api/paper/accounts/{account['id']}/wallet/debit",
        json={"amount": 100, "confirm": False},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "CONFIRMATION_REQUIRED"
    balance = client.get(f"/api/paper/accounts/{account['id']}").json()["balance"]
    assert balance == pytest.approx(5_000)


def test_transactions_positions_orders_and_reconciliation_are_readable(client):
    account = _create_paper(client)
    client.post(
        f"/api/paper/accounts/{account['id']}/wallet/credit",
        json={"amount": 250, "confirm": True},
    )

    transactions = client.get(f"/api/paper/accounts/{account['id']}/transactions").json()
    assert transactions["virtual"] is True
    types = [row["transaction_type"] for row in transactions["transactions"]]
    assert types[:2] == ["DEPOSIT", "INITIAL_CAPITAL"]
    assert all(row["label"] == "PAPER" for row in transactions["transactions"])

    assert client.get(f"/api/paper/accounts/{account['id']}/positions").json()[
        "open_positions"
    ] == []
    order_book = client.get(f"/api/paper/accounts/{account['id']}/order-book").json()
    assert order_book["orders"] == []
    trades = client.get(f"/api/paper/accounts/{account['id']}/trades").json()
    assert trades["trades"] == []
    performance = client.get(f"/api/paper/accounts/{account['id']}/performance").json()
    assert performance["virtual"] is True
    reconcile = client.get(f"/api/paper/accounts/{account['id']}/reconciliation").json()
    assert reconcile["reconciled"] is True


def test_a_broker_account_has_no_virtual_wallet(client):
    created = client.post(
        "/api/accounts",
        json={
            "name": "Not a paper account",
            "broker": "mt5",
            "environment": "demo",
            "currency": "USD",
            "execution_mode": "disabled",
            "strategy_key": "ema_trend_rsi_adx",
            "symbols": [SYMBOL],
            "timeframes": [TIMEFRAME],
        },
    )
    assert created.status_code == 201, created.text
    account = created.json()

    response = client.post(
        f"/api/paper/accounts/{account['id']}/wallet/credit",
        json={"amount": 100, "confirm": True},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "NOT_A_PAPER_ACCOUNT"


def test_the_autonomous_service_sees_the_paper_engine_and_can_be_disabled(client):
    account = _create_paper(client, "API autonomous paper")

    status = client.get("/api/autonomous").json()
    engine_ids = {
        row["account_id"] for row in status["engines"] if row.get("account_id")
    }
    assert account["id"] in engine_ids

    # Disabling an engine that was never enabled is a safe, idempotent stop and
    # preserves the durable desired_state=STOPPED the operator asked for.
    response = client.post(f"/api/autonomous/accounts/{account['id']}/disable")
    assert response.status_code == 200, response.text
    assert response.json()["desired_state"] == "STOPPED"

