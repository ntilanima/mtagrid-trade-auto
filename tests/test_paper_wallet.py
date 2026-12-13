"""The paper account's virtual wallet: an independent simulated account.

These tests pin the financial contract rather than the dashboard:

* initial capital is configuration, not a literal $5,000;
* a deposit and a withdrawal are *capital*, never trading profit;
* a withdrawal cannot break margin or overdraw under concurrency;
* every movement leaves one immutable, reconciling ledger entry;
* two paper accounts never share a dollar.

Nothing is asserted against a hardcoded broker number: expectations are read
from the same configuration the wallet reads.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from app.accounts import AccountService
from app.accounts.service import AccountValidationError
from app.broker.models import OrderRequest, OrderSide
from app.config import settings
from app.db.database import SessionLocal
from app.db.models import (
    ImmutableLedgerError,
    PaperAccount,
    PaperPosition,
    PaperTrade,
    PaperTransaction,
    TradingAccount,
    TradingEngineRecord,
)
from app.market_data.storage import upsert_candles
from app.paper.ledger import LedgerError, PaperLedger
from app.paper.wallet import PaperWallet, PaperWalletError, migrate_paper_ledgers

SYMBOL = "EURUSD"
TIMEFRAME = "H1"


def _paper_account(name: str = "Virtual paper", capital: float = 5_000.0, **overrides) -> dict:
    payload = {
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
    }
    payload.update(overrides)
    return AccountService().create_account(payload)


def _wallet(account: dict, actor: str = "tester") -> PaperWallet:
    return PaperWallet(SessionLocal(), account, settings, actor=actor)


def _ledger(account: dict) -> PaperLedger:
    return PaperLedger(SessionLocal(), account, settings)


def _store_candles(closes: list[float], *, start: datetime | None = None) -> None:
    begin = start or (datetime.now(UTC) - timedelta(hours=len(closes)))
    frame = pd.DataFrame(
        {
            "timestamp": [begin + timedelta(hours=i) for i in range(len(closes))],
            "open": closes,
            "high": [close + 0.0005 for close in closes],
            "low": [close - 0.0005 for close in closes],
            "close": closes,
            "volume": [100.0] * len(closes),
        }
    )
    with SessionLocal() as session:
        upsert_candles(session, frame, SYMBOL, TIMEFRAME, source="synthetic-test")
        session.commit()


def _open_position(account: dict, *, entry: float = 1.1000) -> PaperPosition:
    _store_candles([entry] * 6)
    ledger = _ledger(account)
    return ledger.open_from(
        OrderRequest(
            client_order_id=f"wallet-{account['id'][:8]}",
            signal_id="wallet-signal",
            symbol=SYMBOL,
            side=OrderSide.BUY,
            volume=0.1,
            stop_price=round(entry - 0.0050, 6),
            target_price=round(entry + 0.0100, 6),
            reference_price=entry,
        ),
        timeframe=TIMEFRAME,
        strategy="fake",
        risk_amount=50.0,
        bar_time=datetime.now(UTC) - timedelta(hours=1),
        entry_price=entry,
    )


# --- creation -------------------------------------------------------------


def test_a_paper_account_is_created_with_its_own_capital_and_ledger(clean_db):
    account = _paper_account("Funded paper", capital=7_500)

    assert account["is_paper"] is True
    assert account["account_type"] == "PAPER"
    assert account["broker"] == "paper"
    assert account["execution_mode"] == "paper"
    assert account["status"] == "verified"
    assert account["credentials"]["present"] is False

    wallet = _wallet(account)
    row = wallet.row()
    assert row.trading_account_id == account["id"]
    assert row.balance == pytest.approx(7_500)
    entries = wallet.transactions()
    assert [entry.transaction_type for entry in entries] == ["INITIAL_CAPITAL"]
    assert entries[0].amount == pytest.approx(7_500)
    assert wallet.reconcile()["reconciled"] is True


def test_initial_capital_is_configuration_not_a_literal(clean_db):
    account = _paper_account("Configured paper", capital=1_234.56)

    assert _wallet(account).summary(settle=False)["starting_balance"] == pytest.approx(
        1_234.56
    )
    # The deployment default is only the fallback; it did not overwrite the account.
    assert float(settings.paper_starting_balance) != 1_234.56


def test_a_paper_account_cannot_be_created_live_or_in_a_broker_mode(clean_db):
    service = AccountService()
    with pytest.raises(AccountValidationError):
        service.create_account(
            {
                "name": "Live paper",
                "broker": "paper",
                "environment": "live",
                "execution_mode": "paper",
            }
        )
    with pytest.raises(AccountValidationError):
        service.create_account(
            {
                "name": "Demo paper",
                "broker": "paper",
                "environment": "demo",
                "execution_mode": "demo",
            }
        )


# --- deposits and withdrawals ---------------------------------------------


def test_a_deposit_is_capital_not_trading_profit(clean_db):
    account = _paper_account()
    wallet = _wallet(account)

    result = wallet.deposit(1_500.0, description="virtual top-up", idempotency_key="dep-1")

    assert result["created"] is True
    assert result["transaction"]["transaction_type"] == "DEPOSIT"
    assert result["transaction"]["resulting_balance"] == pytest.approx(6_500)
    summary = wallet.summary(settle=False)
    assert summary["balance"] == pytest.approx(6_500)
    assert summary["deposits_total"] == pytest.approx(6_500)
    assert summary["trading_pnl"] == pytest.approx(0.0)
    # A deposit must never be reported as trading profit.
    assert summary["realised_pnl"] == pytest.approx(0.0)
    assert summary["ledger_reconciled"] is True


def test_a_deposit_is_idempotent_for_a_double_submitted_form(clean_db):
    account = _paper_account()
    wallet = _wallet(account)

    first = wallet.deposit(500, idempotency_key="same-form")
    second = wallet.deposit(500, idempotency_key="same-form")

    assert first["created"] is True
    assert second["created"] is False
    assert second["confirmation"] == first["confirmation"]
    assert wallet.summary(settle=False)["balance"] == pytest.approx(5_500)
    assert (
        len([t for t in wallet.transactions() if t.transaction_type == "DEPOSIT"]) == 1
    )



def test_a_withdrawal_debits_the_balance_and_protects_it(clean_db):
    account = _paper_account()
    wallet = _wallet(account)

    result = wallet.withdraw(900.0, description="virtual withdrawal")

    assert result["transaction"]["transaction_type"] == "WITHDRAWAL"
    assert result["transaction"]["amount"] == pytest.approx(-900)
    summary = wallet.summary(settle=False)
    assert summary["balance"] == pytest.approx(4_100)
    assert summary["withdrawals_total"] == pytest.approx(900)
    assert summary["trading_pnl"] == pytest.approx(0.0)
    assert summary["realised_pnl"] == pytest.approx(0.0)
    assert summary["ledger_reconciled"] is True


@pytest.mark.parametrize("amount", [0, -10, float("nan"), float("inf")])
def test_invalid_amounts_are_refused_without_moving_money(clean_db, amount):
    account = _paper_account()
    wallet = _wallet(account)

    with pytest.raises(PaperWalletError) as refused:
        wallet.deposit(amount)
    assert refused.value.code == "AMOUNT_INVALID"
    assert wallet.summary(settle=False)["balance"] == pytest.approx(5_000)


def test_an_excessive_amount_is_refused(clean_db):
    account = _paper_account()
    wallet = _wallet(account)

    with pytest.raises(PaperWalletError) as refused:
        wallet.deposit(float(settings.paper_wallet_max_amount) + 1)

    assert refused.value.code == "AMOUNT_EXCEEDS_LIMIT"
    assert wallet.summary(settle=False)["balance"] == pytest.approx(5_000)


def test_a_currency_that_is_not_the_account_currency_is_refused(clean_db):
    account = _paper_account()
    wallet = _wallet(account)

    with pytest.raises(PaperWalletError) as refused:
        wallet.deposit(100, currency="EUR")

    assert refused.value.code == "CURRENCY_MISMATCH"


def test_a_withdrawal_above_the_balance_is_refused_and_writes_nothing(clean_db):
    account = _paper_account()
    wallet = _wallet(account)
    before = len(wallet.transactions())

    with pytest.raises(PaperWalletError) as refused:
        wallet.withdraw(5_000.01)

    assert refused.value.code in (
        "INSUFFICIENT_WITHDRAWABLE_FUNDS",
        "INSUFFICIENT_FUNDS",
    )
    assert wallet.summary(settle=False)["balance"] == pytest.approx(5_000)
    assert len(wallet.transactions()) == before


def test_open_positions_keep_their_margin_out_of_reach(clean_db):
    account = _paper_account()
    _open_position(account)
    wallet = _wallet(account)

    summary = wallet.summary(settle=False)
    assert summary["used_margin"] > 0
    assert summary["withdrawable"] < summary["balance"]

    with pytest.raises(PaperWalletError) as refused:
        wallet.withdraw(summary["balance"] - 1)
    assert refused.value.code == "INSUFFICIENT_WITHDRAWABLE_FUNDS"

    # Exactly the withdrawable amount is allowed, and it leaves no negative free margin.
    wallet.withdraw(summary["withdrawable"])
    after = wallet.summary(settle=False)
    assert after["free_margin"] >= -0.01
    assert after["balance"] >= 0


def test_a_floating_loss_is_protected_before_a_withdrawal(clean_db):
    account = _paper_account()
    _open_position(account, entry=1.1000)
    # The market moves against the long position: equity falls below balance.
    _store_candles([1.1000, 1.0800])
    wallet = _wallet(account)

    summary = wallet.summary(settle=False)
    assert summary["floating_pnl"] < 0
    assert summary["withdrawable"] <= summary["equity"] - summary["used_margin"] + 0.01
    with pytest.raises(PaperWalletError):
        wallet.withdraw(summary["balance"])


def test_concurrent_withdrawals_cannot_overdraw_the_wallet(clean_db):
    account = _paper_account(capital=1_000.0)
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def attempt() -> None:
        session = SessionLocal()
        try:
            wallet = PaperWallet(session, account, settings, actor="thread")
            barrier.wait(timeout=5)
            wallet.withdraw(800)
            outcomes.append("ok")
        except PaperWalletError as exc:
            outcomes.append(exc.code)
        except Exception as exc:  # noqa: BLE001 - a database lock is a refusal too
            outcomes.append(type(exc).__name__)
        finally:
            session.close()

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    wallet = _wallet(account)
    summary = wallet.summary(settle=False)
    assert summary["balance"] >= 0
    assert outcomes.count("ok") <= 1
    # At most one withdrawal of 800 can fit in a 1,000 wallet.
    assert summary["withdrawals_total"] <= 800.01
    assert summary["balance"] >= 199.99



# --- immutability and reconciliation --------------------------------------


def test_a_completed_ledger_entry_cannot_be_edited_or_deleted(clean_db):
    account = _paper_account()
    _wallet(account).deposit(100)
    session = SessionLocal()
    try:
        entry = session.query(PaperTransaction).filter_by(transaction_type="DEPOSIT").one()
        entry.amount = 1_000_000
        with pytest.raises(ImmutableLedgerError):
            session.commit()
        session.rollback()

        entry = session.query(PaperTransaction).filter_by(transaction_type="DEPOSIT").one()
        session.delete(entry)
        with pytest.raises(ImmutableLedgerError):
            session.commit()
        session.rollback()
    finally:
        session.close()


def test_balance_equals_the_sum_of_the_complete_ledger_after_a_trade(clean_db):
    account = _paper_account()
    _open_position(account)
    wallet = _wallet(account)
    wallet.deposit(250)
    wallet.withdraw(125)

    ledger = _ledger(account)
    position = ledger.positions()[0]
    trade = ledger.record_close(position, 1.1100, "TAKE_PROFIT")

    reconciliation = _wallet(account).reconcile()
    assert trade.pnl > 0
    assert reconciliation["reconciled"] is True
    assert reconciliation["ledger_total"] == pytest.approx(reconciliation["balance"])
    totals = reconciliation["totals"]
    assert totals["deposits_total"] == pytest.approx(5_250)
    assert totals["withdrawals_total"] == pytest.approx(125)
    assert totals["trading_pnl"] > 0
    assert totals["commissions_total"] >= 0


def test_two_paper_accounts_never_share_money_or_positions(clean_db):
    first = _paper_account("Paper A", capital=5_000)
    second = _paper_account("Paper B", capital=3_000)
    first_wallet = _wallet(first)
    second_wallet = _wallet(second)

    first_wallet.deposit(1_000)
    second_wallet.withdraw(500)
    _open_position(first)

    assert first_wallet.summary(settle=False)["balance"] == pytest.approx(6_000)
    assert second_wallet.summary(settle=False)["balance"] == pytest.approx(2_500)
    assert len(first_wallet.positions()) == 1
    assert second_wallet.positions() == []
    assert first_wallet.row().id != second_wallet.row().id
    assert first_wallet.reconcile()["reconciled"] is True
    assert second_wallet.reconcile()["reconciled"] is True


# --- migration -------------------------------------------------------------


def test_a_legacy_ledger_is_backfilled_once_and_reconciles(clean_db):
    with SessionLocal() as session:
        row = PaperAccount(
            trading_account_id=None,
            currency="USD",
            starting_balance=5_000,
            balance=4_800,
            label="PAPER",
        )
        session.add(row)
        session.commit()
        row_id = row.id
        session.add(
            PaperTrade(
                account_id=row_id,
                symbol=SYMBOL,
                timeframe=TIMEFRAME,
                direction="SELL",
                lots=0.1,
                entry_price=1.1,
                exit_price=1.09,
                stop_price=1.11,
                target_price=1.08,
                opened_at=datetime.now(UTC),
                pnl=-200,
                exit_reason="STOP_LOSS",
                label="PAPER",
            )
        )
        session.commit()

    with SessionLocal() as session:
        first = migrate_paper_ledgers(session, settings)
        second = migrate_paper_ledgers(session, settings)
        assert first["initial_capital_written"] >= 1
        assert second["initial_capital_written"] == 0

        entries = (
            session.query(PaperTransaction)
            .filter(PaperTransaction.account_id == row_id)
            .order_by(PaperTransaction.id)
            .all()
        )
        assert [entry.transaction_type for entry in entries] == [
            "INITIAL_CAPITAL",
            "ADJUSTMENT",
        ]
        assert entries[1].amount == pytest.approx(-200)
        assert sum(entry.amount for entry in entries) == pytest.approx(4_800)
        # The retained trade was not deleted and the balance was not rewritten.
        assert session.get(PaperAccount, row_id).balance == pytest.approx(4_800)
        assert session.query(PaperTrade).filter_by(account_id=row_id).count() == 1


def test_a_legacy_sandbox_with_history_is_adopted_in_place(clean_db):
    with SessionLocal() as session:
        row = PaperAccount(
            trading_account_id=None,
            currency="USD",
            starting_balance=5_000,
            balance=5_250,
            label="PAPER",
        )
        session.add(row)
        session.commit()
        row_id = row.id

    with SessionLocal() as session:
        report = migrate_paper_ledgers(session, settings)
        adopted = report["adopted_account_ids"]
        assert len(adopted) == 1

        ledger_row = session.get(PaperAccount, row_id)
        assert ledger_row.trading_account_id == adopted[0]
        account = session.get(TradingAccount, adopted[0])
        assert account.broker == "paper"
        assert account.execution_mode == "paper"
        assert account.environment == "demo"
        assert account.is_deleted is False
        engine = (
            session.query(TradingEngineRecord)
            .filter_by(account_id=adopted[0])
            .one()
        )
        assert engine.state == "STOPPED"
        assert ledger_row.balance == pytest.approx(5_250)

    with SessionLocal() as session:
        again = migrate_paper_ledgers(session, settings)
        assert again["adopted_account_ids"] == []
        assert session.query(TradingAccount).filter_by(broker="paper").count() == 1



def test_an_untouched_ledger_can_be_reconfigured_then_locks_after_activity(clean_db):
    account = _paper_account("Recapitalised paper", capital=5_000)

    AccountService().update_account(
        account["id"], {"settings": {"paper_starting_balance": 7_500}}
    )
    wallet = _wallet(account)
    summary = wallet.summary(settle=False)
    assert summary["starting_balance"] == pytest.approx(7_500)
    assert summary["balance"] == pytest.approx(7_500)
    assert summary["ledger_reconciled"] is True
    # The opening entry is not edited; the change is a traceable correction.
    assert any(row.transaction_type == "CORRECTION" for row in wallet.transactions())

    wallet.deposit(100)
    with pytest.raises(AccountValidationError) as refused:
        AccountService().update_account(
            account["id"], {"settings": {"paper_starting_balance": 8_000}}
        )
    assert refused.value.code == "PAPER_CAPITAL_LOCKED"



def test_a_single_empty_sandbox_is_adopted_rather_than_duplicated(clean_db):
    with SessionLocal() as session:
        row = PaperAccount(
            trading_account_id=None,
            currency="USD",
            starting_balance=5_000,
            balance=5_000,
            label="PAPER",
        )
        session.add(row)
        session.commit()
        row_id = row.id

    with SessionLocal() as session:
        report = migrate_paper_ledgers(session, settings)
        assert len(report["adopted_account_ids"]) == 1
        ledger_row = session.get(PaperAccount, row_id)
        assert ledger_row.trading_account_id == report["adopted_account_ids"][0]
        assert ledger_row.balance == pytest.approx(5_000)
        assert session.query(TradingAccount).filter_by(broker="paper").count() == 1

    with SessionLocal() as session:
        again = migrate_paper_ledgers(session, settings)
        assert again["adopted_account_ids"] == []
        assert session.query(TradingAccount).filter_by(broker="paper").count() == 1



def test_a_position_cannot_be_closed_twice(clean_db):
    account = _paper_account()
    position = _open_position(account)
    ledger = _ledger(account)

    first = ledger.record_close(position, 1.1100, "TAKE_PROFIT")
    with pytest.raises(LedgerError) as refused:
        ledger.record_close(position, 1.1200, "TAKE_PROFIT")

    assert refused.value.code == "POSITION_CLOSED"
    assert len(_ledger(account).trades(limit=10)) == 1
    expected = 5_000 + float(first.pnl)
    assert _wallet(account).summary(settle=False)["balance"] == pytest.approx(
        expected, abs=0.02
    )

