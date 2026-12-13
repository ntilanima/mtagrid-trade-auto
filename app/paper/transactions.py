"""Shared helpers for a paper account's immutable virtual ledger.

Both writers use these functions:

* :mod:`app.paper.wallet` — deposits, withdrawals and operator adjustments;
* :mod:`app.paper.ledger` — the P&L, commission and swap components of a closed
  simulated trade.

The ledger is append-only.  A correction is a new ``ADJUSTMENT`` or
``CORRECTION`` row; a completed row is never edited or deleted (enforced by the
SQLAlchemy events on :class:`app.db.models.PaperTransaction`).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import PaperTransaction

__all__ = [
    "ACCOUNTING_TYPES",
    "CREDIT_TYPES",
    "PAPER_LABEL",
    "TRANSACTION_TYPES",
    "VIRTUAL_FUNDS_NOTE",
    "accounting_totals",
    "money",
    "new_reference",
    "new_transaction",
    "transaction_payload",
]

PAPER_LABEL = "PAPER"
MONEY_STEP = Decimal("0.01")
VIRTUAL_FUNDS_NOTE = (
    "Virtual simulated funds only. They have no monetary value and cannot be "
    "withdrawn to a bank, broker or payment provider."
)

#: Every category a row may carry.  Deposits and withdrawals are deliberately
#: kept apart from trading P&L so a funded account is never reported as a
#: profitable one.
TRANSACTION_TYPES = (
    "INITIAL_CAPITAL",
    "DEPOSIT",
    "WITHDRAWAL",
    "ADJUSTMENT",
    "CORRECTION",
    "TRADE_PNL",
    "COMMISSION",
    "SWAP",
)
CREDIT_TYPES = ("INITIAL_CAPITAL", "DEPOSIT", "ADJUSTMENT", "CORRECTION", "TRADE_PNL")
ACCOUNTING_TYPES = ("TRADE_PNL", "COMMISSION", "SWAP")


def money(value: Any) -> float:
    """Account money is two decimal places, rounded half up.

    A float is only ever the storage type; every comparison and every balance
    step goes through :class:`~decimal.Decimal`, so a run of 0.1 additions does
    not drift away from the ledger.
    """

    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"not a monetary amount: {value!r}") from exc
    if not amount.is_finite():
        raise ValueError(f"not a monetary amount: {value!r}")
    return float(amount.quantize(MONEY_STEP, rounding=ROUND_HALF_UP))


def new_reference(prefix: str = "PTX") -> str:
    """A unique, human-readable transaction reference."""

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{stamp}-{uuid.uuid4().hex[:8].upper()}"

def new_transaction(
    *,
    account_id: int,
    transaction_type: str,
    amount: float,
    currency: str,
    previous_balance: float,
    resulting_balance: float,
    initiated_by: str = "operator",
    description: str = "",
    idempotency_key: str | None = None,
    group_id: str | None = None,
    related_position_id: int | None = None,
    related_trade_id: int | None = None,
    detail: dict | None = None,
    reference_prefix: str = "PTX",
) -> PaperTransaction:
    """Build an append-only ledger row without committing it.

    The caller updates the account balance in the same database transaction, so
    either both the balance and its evidence land or neither does.
    """

    return PaperTransaction(
        transaction_id=str(uuid.uuid4()),
        reference=new_reference(reference_prefix),
        account_id=int(account_id),
        transaction_type=str(transaction_type).upper(),
        amount=money(amount),
        currency=str(currency or "USD").upper(),
        previous_balance=money(previous_balance),
        resulting_balance=money(resulting_balance),
        status="COMPLETED",
        initiated_by=(initiated_by or "operator")[:64],
        description=(description or "")[:2000],
        idempotency_key=(idempotency_key or None),
        group_id=group_id,
        related_position_id=related_position_id,
        related_trade_id=related_trade_id,
        detail=dict(detail or {}),
        label=PAPER_LABEL,
    )


def accounting_totals(session: Session, account_id: int) -> dict[str, float]:
    """Sum each accounting category for one paper ledger.

    A separate total per category is what stops a deposit being reported as a
    trading profit: the console reads ``deposits_total`` and ``trading_pnl`` as
    different facts even though both are money in the same balance.
    """

    rows = session.execute(
        select(
            PaperTransaction.transaction_type,
            func.coalesce(func.sum(PaperTransaction.amount), 0.0),
        )
        .where(
            PaperTransaction.account_id == int(account_id),
            PaperTransaction.status == "COMPLETED",
        )
        .group_by(PaperTransaction.transaction_type)
    ).all()
    totals = {key: 0.0 for key in TRANSACTION_TYPES}
    for transaction_type, total in rows:
        totals[str(transaction_type).upper()] = money(total or 0.0)
    totals["deposits_total"] = money(
        totals["INITIAL_CAPITAL"] + totals["DEPOSIT"] + totals["CORRECTION"]
    )
    totals["withdrawals_total"] = money(abs(totals["WITHDRAWAL"]))
    totals["adjustments_total"] = money(totals["ADJUSTMENT"])
    totals["trading_pnl"] = money(totals["TRADE_PNL"])
    totals["commissions_total"] = money(abs(totals["COMMISSION"]))
    totals["swaps_total"] = money(abs(totals["SWAP"]))
    totals["ledger_total"] = money(sum(totals[key] for key in TRANSACTION_TYPES))
    return totals


def transaction_payload(row: PaperTransaction) -> dict[str, Any]:
    """A dashboard-safe ledger entry.  Explicitly labelled virtual."""

    return {
        "id": row.id,
        "transaction_id": row.transaction_id,
        "reference": row.reference,
        "account_id": row.account_id,
        "transaction_type": row.transaction_type,
        "amount": row.amount,
        "currency": row.currency,
        "previous_balance": row.previous_balance,
        "resulting_balance": row.resulting_balance,
        "status": row.status,
        "initiated_by": row.initiated_by,
        "description": row.description,
        "idempotency_key": row.idempotency_key,
        "group_id": row.group_id,
        "related_position_id": row.related_position_id,
        "related_trade_id": row.related_trade_id,
        "detail": dict(row.detail or {}),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "label": row.label,
        "virtual": True,
        "note": VIRTUAL_FUNDS_NOTE,
    }

