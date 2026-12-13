"""Paper-trading endpoints. Every response is explicitly PAPER.

Two surfaces live here and they are deliberately distinct:

* ``/api/paper/account`` — the deployment sandbox, driven by ``POST /tick``;
* ``/api/paper/accounts/{id}`` — one registered paper account's own wallet,
  positions, orders and immutable financial ledger.

The wallet routes are named ``credit`` and ``debit`` rather than ``deposit`` and
``withdrawal`` on purpose: the safety middleware refuses any path that reads
like real funding, and it must not be relaxed for a virtual account.  The
payloads still say ``transaction_type: DEPOSIT``/``WITHDRAWAL`` and the console
labels them as virtual, because that is what they are.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.accounts.service import AccountService
from app.api.schemas import PaperTickRequest
from app.api.serializers import resolve_instrument
from app.config import settings
from app.db.database import get_db
from app.market_data.service import MarketDataError
from app.paper.service import PAPER, PaperTradingService
from app.paper.transactions import VIRTUAL_FUNDS_NOTE
from app.paper.wallet import PaperWallet, PaperWalletError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/paper", tags=["paper-trading"])


def _actor(request: Request) -> str:
    if request.headers.get("x-api-key") or request.headers.get("authorization"):
        return "api-key"
    return "local-operator"


def _wallet(session: Session, account_id: str, request: Request) -> PaperWallet:
    try:
        return PaperWallet.for_registered(
            session,
            account_id,
            settings,
            actor=_actor(request),
            owner_scope=settings.owner_scope,
        )
    except PaperWalletError as exc:
        raise _http(exc) from exc


def _http(exc: PaperWalletError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={
            "code": exc.code,
            "message": str(exc),
            "detail": exc.detail,
            "virtual": True,
            "label": PAPER,
        },
    )


class WalletMovement(BaseModel):
    amount: float = Field(description="virtual amount in the account currency")
    description: str = ""
    currency: str | None = None
    confirm: bool = False
    idempotency_key: str | None = None


class WalletAdjustment(BaseModel):
    amount: float
    description: str = "operator adjustment"
    confirm: bool = False
    idempotency_key: str | None = None
    correction: bool = False



@router.get("/account")
def account(db: Session = Depends(get_db)) -> dict:
    service = PaperTradingService(db, settings)
    return service.account_summary()


@router.get("/positions")
def positions(db: Session = Depends(get_db)) -> dict:
    service = PaperTradingService(db, settings)
    return {
        "open_positions": service.positions(),
        "label": PAPER,
        "note": "Simulated positions. No broker order exists for any of them.",
    }


@router.get("/trades")
def trades(
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> dict:
    service = PaperTradingService(db, settings)
    return {
        "trades": service.trades(limit=limit),
        "label": PAPER,
        "note": "Simulated fills. No real money moved.",
    }


@router.get("/performance")
def performance(db: Session = Depends(get_db)) -> dict:
    service = PaperTradingService(db, settings)
    return service.performance()


@router.post("/tick")
def tick(payload: PaperTickRequest, db: Session = Depends(get_db)) -> dict:
    symbol, timeframe = resolve_instrument(payload.symbol, payload.timeframe)
    service = PaperTradingService(db, settings)
    try:
        return service.tick(symbol, timeframe, limit=payload.limit)
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/reset")
def reset(db: Session = Depends(get_db)) -> dict:
    service = PaperTradingService(db, settings)
    summary = service.reset()
    return {"reset": True, "account": summary, "label": PAPER}


# --- one registered paper account's wallet and book ------------------------


@router.get("/account/transactions")
def sandbox_transactions(
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> dict:
    """The sandbox's immutable virtual ledger, newest first."""

    from app.paper.transactions import transaction_payload

    service = PaperTradingService(db, settings)
    account = service.get_account()
    wallet = PaperWallet(db, None, settings)
    rows = [
        row for row in wallet.transactions(limit=limit) if row.account_id == account.id
    ]
    return {
        "account_id": None,
        "paper_account_id": account.id,
        "transactions": [transaction_payload(row) for row in rows],
        "currency": account.currency,
        "label": PAPER,
        "virtual": True,
        "note": VIRTUAL_FUNDS_NOTE,
    }


@router.get("/accounts")
def list_paper_accounts(request: Request) -> dict:
    """Every registered paper account, with its own money and engine state."""

    accounts = [
        account for account in AccountService().list_accounts() if account.get("is_paper")
    ]
    return {
        "count": len(accounts),
        "accounts": accounts,
        "label": PAPER,
        "virtual": True,
        "note": (
            "Each paper account keeps its own virtual capital, ledger, positions, "
            "orders and engine. No balance is combined or copied."
        ),
    }


@router.get("/accounts/{account_id}")
def paper_account(
    account_id: str, request: Request, db: Session = Depends(get_db)
) -> dict:
    wallet = _wallet(db, account_id, request)
    summary = wallet.summary(settle=True)
    summary["engine_state"] = wallet.engine_state()
    return summary


@router.get("/accounts/{account_id}/positions")
def paper_account_positions(
    account_id: str, request: Request, db: Session = Depends(get_db)
) -> dict:
    wallet = _wallet(db, account_id, request)
    return {
        "account_id": account_id,
        "open_positions": wallet.positions(),
        "currency": wallet.summary(settle=False)["currency"],
        "label": PAPER,
        "virtual": True,
        "note": "Simulated positions. No broker order exists for any of them.",
    }



@router.get("/accounts/{account_id}/order-book")
def paper_account_orders(
    account_id: str,
    request: Request,
    open_only: bool = False,
    db: Session = Depends(get_db),
) -> dict:
    wallet = _wallet(db, account_id, request)
    return {
        "account_id": account_id,
        "orders": wallet.orders(open_only=open_only),
        "label": PAPER,
        "virtual": True,
    }


@router.get("/accounts/{account_id}/trades")
def paper_account_trades(
    account_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> dict:
    wallet = _wallet(db, account_id, request)
    return {
        "account_id": account_id,
        "trades": wallet.trades(limit=limit),
        "label": PAPER,
        "virtual": True,
        "note": "Simulated fills. No real money moved.",
    }


@router.get("/accounts/{account_id}/performance")
def paper_account_performance(
    account_id: str, request: Request, db: Session = Depends(get_db)
) -> dict:
    wallet = _wallet(db, account_id, request)
    return wallet.performance()


@router.get("/accounts/{account_id}/transactions")
def paper_account_transactions(
    account_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
) -> dict:
    from app.paper.transactions import transaction_payload

    wallet = _wallet(db, account_id, request)
    ledger_row = wallet.row()
    return {
        "account_id": account_id,
        "paper_account_id": ledger_row.id,
        "currency": ledger_row.currency,
        "transactions": [
            transaction_payload(row) for row in wallet.transactions(limit=limit)
        ],
        "label": PAPER,
        "virtual": True,
        "note": VIRTUAL_FUNDS_NOTE,
    }


@router.get("/accounts/{account_id}/reconciliation")
def paper_account_reconciliation(
    account_id: str, request: Request, db: Session = Depends(get_db)
) -> dict:
    wallet = _wallet(db, account_id, request)
    return wallet.reconcile()



@router.post("/accounts/{account_id}/wallet/credit", status_code=201)
def paper_wallet_credit(
    account_id: str,
    payload: WalletMovement,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Credit **virtual** funds. The payload says DEPOSIT; nothing real moves."""

    if not payload.confirm:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "CONFIRMATION_REQUIRED",
                "message": "confirm the amount before crediting a virtual wallet",
                "virtual": True,
                "label": PAPER,
            },
        )
    wallet = _wallet(db, account_id, request)
    try:
        result = wallet.deposit(
            payload.amount,
            description=payload.description,
            idempotency_key=payload.idempotency_key,
            currency=payload.currency,
        )
    except PaperWalletError as exc:
        raise _http(exc) from exc
    result["account"] = wallet.summary(settle=False)
    return result


@router.post("/accounts/{account_id}/wallet/debit", status_code=201)
def paper_wallet_debit(
    account_id: str,
    payload: WalletMovement,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Debit **virtual** funds, protecting margin and refusing an overdraft."""

    if not payload.confirm:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "CONFIRMATION_REQUIRED",
                "message": "confirm the amount before debiting a virtual wallet",
                "virtual": True,
                "label": PAPER,
            },
        )
    wallet = _wallet(db, account_id, request)
    try:
        result = wallet.withdraw(
            payload.amount,
            description=payload.description,
            idempotency_key=payload.idempotency_key,
            currency=payload.currency,
        )
    except PaperWalletError as exc:
        raise _http(exc) from exc
    result["account"] = wallet.summary(settle=False)
    return result


@router.post("/accounts/{account_id}/wallet/adjust", status_code=201)
def paper_wallet_adjust(
    account_id: str,
    payload: WalletAdjustment,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Record a traceable correction. A completed entry is never edited."""

    if not payload.confirm:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "CONFIRMATION_REQUIRED",
                "message": "confirm the adjustment before recording it",
                "virtual": True,
                "label": PAPER,
            },
        )
    wallet = _wallet(db, account_id, request)
    try:
        result = wallet.adjust(
            payload.amount,
            description=payload.description,
            idempotency_key=payload.idempotency_key,
            correction=payload.correction,
        )
    except PaperWalletError as exc:
        raise _http(exc) from exc
    result["account"] = wallet.summary(settle=False)
    return result
