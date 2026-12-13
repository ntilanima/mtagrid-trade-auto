"""The virtual wallet of one paper account.

A paper account is a normal trading account whose execution adapter is the
internal ledger.  This module adds the part a trading account needs and a
simulation row did not have: **money that can be put in and taken out**, every
movement recorded in an immutable ledger.

Two rules shape every method here:

* **It is not a broker.**  Deposits and withdrawals are simulated credits and
  debits in account currency.  Nothing leaves the platform and no route can
  reach a payment or broker funding API.
* **The ledger is the evidence.**  A balance is never written without a
  ``paper_transactions`` row recording the previous balance, the signed amount
  and the resulting balance in the same database transaction.  Concurrent
  credits/debits use a compare-and-set on the stored balance, so two requests
  cannot both spend the last dollar.

The account's own ledger (:class:`app.paper.ledger.PaperLedger`) remains the
book of positions and trades; this wallet is the cash account behind it.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.backtest.metrics import compute_metrics
from app.config import Settings, settings
from app.db.models import (
    BrokerConnection,
    PaperAccount,
    PaperOrder,
    PaperPosition,
    PaperTrade,
    PaperTransaction,
    TradingAccount,
    TradingEngineRecord,
)
from app.paper.ledger import PaperLedger
from app.paper.transactions import (
    PAPER_LABEL,
    VIRTUAL_FUNDS_NOTE,
    accounting_totals,
    money,
    new_transaction,
    transaction_payload,
)

__all__ = [
    "PaperWallet",
    "PaperWalletError",
    "migrate_paper_ledgers",
]

logger = logging.getLogger(__name__)

#: How many compare-and-set attempts a balance change makes before reporting a
#: concurrent modification.  Each retry re-reads the balance, so a lost race is
#: never treated as a successful write.
BALANCE_ATTEMPTS = 5

_DEFAULT_MAX_AMOUNT = 10_000_000.0


class PaperWalletError(RuntimeError):
    """A wallet operation was refused, with a stable code for the API."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "PAPER_WALLET_REFUSED",
        status_code: int = 409,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.detail = detail or {}


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _decimal(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise PaperWalletError(
            "amount must be a number", code="AMOUNT_INVALID", status_code=422
        )
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise PaperWalletError(
            "amount must be a number", code="AMOUNT_INVALID", status_code=422
        ) from exc
    if not amount.is_finite():
        raise PaperWalletError(
            "amount must be finite", code="AMOUNT_INVALID", status_code=422
        )
    return amount


def _ensure_initial_capital(
    session: Session,
    row: PaperAccount,
    *,
    actor: str = "migration",
    commit: bool = True,
) -> bool:
    """Write the opening entries for one ledger row, once.

    A ledger with any entry is left untouched.  A legacy row whose balance no
    longer equals its starting capital gets one traceable ``ADJUSTMENT`` for the
    difference, so the migration neither invents trades nor rewrites the
    balance.
    """

    existing = session.execute(
        select(func.count(PaperTransaction.id)).where(
            PaperTransaction.account_id == row.id
        )
    ).scalar_one()
    if existing:
        return False

    starting = money(row.starting_balance)
    balance = money(row.balance)
    previous = 0.0
    if starting > 0:
        session.add(
            new_transaction(
                account_id=row.id,
                transaction_type="INITIAL_CAPITAL",
                amount=starting,
                currency=row.currency,
                previous_balance=previous,
                resulting_balance=starting,
                initiated_by=actor,
                description=(
                    "initial virtual capital for this paper account; recorded once "
                    "when the ledger was created"
                ),
            )
        )
        previous = starting
    difference = money(balance - previous)
    if abs(difference) >= 0.005:
        session.add(
            new_transaction(
                account_id=row.id,
                transaction_type="ADJUSTMENT",
                amount=difference,
                currency=row.currency,
                previous_balance=previous,
                resulting_balance=balance,
                initiated_by="migration",
                description=(
                    "retained simulated trading history reconciled to the stored "
                    "balance during the paper-ledger migration"
                ),
            )
        )
    if commit:
        session.commit()
    return True


class PaperWallet:
    """Virtual cash operations for exactly one paper account."""

    def __init__(
        self,
        session: Session,
        account: Mapping[str, Any] | TradingAccount | PaperAccount | None = None,
        config: Settings | None = None,
        *,
        actor: str = "local-operator",
    ) -> None:
        self.session = session
        self.config = config or settings
        if isinstance(account, PaperAccount):
            #: A ledger row on its own cannot tell the wallet which registry row
            #: owns it; resolve through ``trading_account_id`` so the ordinary
            #: ledger path is used (and the sandbox keeps its NULL identity).
            account = (
                session.get(TradingAccount, account.trading_account_id)
                if account.trading_account_id
                else None
            )
        self.account = account
        self.actor = (actor or "local-operator")[:64]
        self._ledger: PaperLedger | None = None

    # --- identity -------------------------------------------------------
    @classmethod
    def for_registered(
        cls,
        session: Session,
        account_id: str,
        config: Settings | None = None,
        *,
        actor: str = "local-operator",
        owner_scope: str | None = None,
    ) -> PaperWallet:
        """Load one registered paper account, or refuse with a stable code."""

        row = session.get(TradingAccount, str(account_id))
        if row is None or row.is_deleted:
            raise PaperWalletError(
                f"no trading account {account_id!r}",
                code="ACCOUNT_NOT_FOUND",
                status_code=404,
            )
        if owner_scope and (row.owner_scope or "").strip().lower() != owner_scope.strip().lower():
            # Ownership is part of the identity: an account outside the caller's
            # scope is indistinguishable from one that does not exist.
            raise PaperWalletError(
                f"no trading account {account_id!r}",
                code="ACCOUNT_NOT_FOUND",
                status_code=404,
            )
        wallet = cls(session, row, config, actor=actor)
        wallet._assert_paper()
        return wallet

    @property
    def trading_account_id(self) -> str | None:
        account = self.account
        if account is None:
            return None
        if isinstance(account, PaperAccount):
            return account.trading_account_id
        if isinstance(account, Mapping):
            return str(account.get("id") or "") or None
        return getattr(account, "id", None) or None

    @property
    def is_sandbox(self) -> bool:
        return self.trading_account_id is None

    def _field(self, name: str, default: Any = None) -> Any:
        account = self.account
        if account is None:
            return default
        if isinstance(account, Mapping):
            return account.get(name, default)
        return getattr(account, name, default)

    @property
    def execution_mode(self) -> str:
        if isinstance(self.account, PaperAccount):
            return "paper"
        return str(self._field("execution_mode") or "").strip().lower()

    @property
    def is_paper_account(self) -> bool:
        if self.account is None or isinstance(self.account, PaperAccount):
            return True
        return self.execution_mode == "paper" or str(self._field("broker") or "") == "paper"

    def _assert_paper(self) -> None:
        if not self.is_paper_account:
            raise PaperWalletError(
                "this account is not a paper account; only a virtual account has a "
                "virtual wallet",
                code="NOT_A_PAPER_ACCOUNT",
                status_code=409,
            )

    @property
    def currency(self) -> str:
        return str(
            self._field("currency") or self.config.account_currency or "USD"
        ).upper()

    def ledger(self) -> PaperLedger:
        if self._ledger is None:
            self._ledger = PaperLedger(self.session, self.account, self.config)
        return self._ledger

    def row(self) -> PaperAccount:
        return self.ledger().row()

    @property
    def max_amount(self) -> float:
        try:
            value = float(
                getattr(self.config, "paper_wallet_max_amount", _DEFAULT_MAX_AMOUNT)
                or _DEFAULT_MAX_AMOUNT
            )
        except (TypeError, ValueError):
            value = _DEFAULT_MAX_AMOUNT
        return value if value > 0 else _DEFAULT_MAX_AMOUNT

    # --- provisioning ---------------------------------------------------
    def ensure_initial_capital(self, *, commit: bool = True) -> bool:
        """Give a ledger with no entries its ``INITIAL_CAPITAL`` evidence.

        Idempotent: a ledger that already has any entry is left alone.  A legacy
        row whose balance no longer equals its starting capital gets one
        traceable ``ADJUSTMENT`` for the difference, so the migration neither
        invents trades nor rewrites the balance.
        """

        return _ensure_initial_capital(
            self.session, self.row(), actor=self.actor, commit=commit
        )

    # --- reads ----------------------------------------------------------
    def transactions(self, limit: int = 100) -> list[PaperTransaction]:
        return list(
            self.session.execute(
                select(PaperTransaction)
                .where(PaperTransaction.account_id == self.row().id)
                .order_by(PaperTransaction.id.desc())
                .limit(max(1, int(limit)))
            ).scalars().all()
        )

    def by_idempotency_key(self, key: str | None) -> PaperTransaction | None:
        if not key:
            return None
        return self.session.execute(
            select(PaperTransaction).where(
                PaperTransaction.account_id == self.row().id,
                PaperTransaction.idempotency_key == str(key),
            )
        ).scalars().first()

    def withdrawable(self, balance: float | None = None) -> float:
        """Virtual funds that can leave the wallet without breaking margin.

        ``min(balance, equity - used_margin)``.  When a floating loss has pushed
        equity below the balance, the loss is protected first; when positions
        reserve margin, that margin cannot be withdrawn.  A negative result is
        reported as zero, never as a licence to overdraw.
        """

        current = money(self.row().balance if balance is None else balance)
        ledger = self.ledger()
        available = ledger.equity() - ledger.used_margin()
        return money(max(0.0, min(current, available)))

    def _validate_amount(
        self, amount: Any, *, allow_negative: bool = False, currency: str | None = None
    ) -> tuple[Decimal, float]:
        raw = _decimal(amount)
        rounded_value = money(raw)
        rounded = Decimal(str(rounded_value))
        if rounded == 0:
            raise PaperWalletError(
                "amount must be greater than zero",
                code="AMOUNT_INVALID",
                status_code=422,
            )
        if not allow_negative and rounded < 0:
            raise PaperWalletError(
                "amount must be positive",
                code="AMOUNT_INVALID",
                status_code=422,
            )
        value = float(abs(rounded))
        if value > self.max_amount:
            raise PaperWalletError(
                f"amount exceeds the virtual wallet limit of {self.max_amount:,.2f}",
                code="AMOUNT_EXCEEDS_LIMIT",
                status_code=422,
                detail={"max_amount": self.max_amount},
            )
        if currency and str(currency).strip().upper() != self.currency:
            raise PaperWalletError(
                f"this wallet holds {self.currency}; a {str(currency).upper()} "
                "amount cannot be credited without a conversion rate",
                code="CURRENCY_MISMATCH",
                status_code=422,
                detail={"account_currency": self.currency},
            )
        return rounded, value

    # --- money movement -------------------------------------------------
    def deposit(
        self,
        amount: Any,
        *,
        description: str = "",
        idempotency_key: str | None = None,
        currency: str | None = None,
    ) -> dict[str, Any]:
        """Credit virtual funds into this paper account."""

        return self._apply(
            "DEPOSIT",
            amount,
            description=description or "virtual deposit into this paper account",
            idempotency_key=idempotency_key,
            currency=currency,
            withdraw=False,
        )

    def withdraw(
        self,
        amount: Any,
        *,
        description: str = "",
        idempotency_key: str | None = None,
        currency: str | None = None,
    ) -> dict[str, Any]:
        """Debit virtual funds, protecting required margin and never overdrawing."""

        return self._apply(
            "WITHDRAWAL",
            amount,
            description=description or "virtual withdrawal from this paper account",
            idempotency_key=idempotency_key,
            currency=currency,
            withdraw=True,
        )

    def adjust(
        self,
        amount: Any,
        *,
        description: str = "operator adjustment",
        idempotency_key: str | None = None,
        correction: bool = False,
    ) -> dict[str, Any]:
        """Record a traceable signed adjustment (a correction, never an edit)."""

        return self._apply(
            "CORRECTION" if correction else "ADJUSTMENT",
            amount,
            description=description,
            idempotency_key=idempotency_key,
            currency=None,
            withdraw=False,
            allow_negative=True,
        )

    def _apply(
        self,
        transaction_type: str,
        amount: Any,
        *,
        description: str,
        idempotency_key: str | None,
        currency: str | None,
        withdraw: bool,
        allow_negative: bool = False,
    ) -> dict[str, Any]:
        self._assert_paper()
        rounded, value = self._validate_amount(
            amount, allow_negative=allow_negative, currency=currency
        )
        signed = -value if withdraw else value
        if allow_negative and rounded < 0:
            signed = -value

        existing = self.by_idempotency_key(idempotency_key)
        if existing is not None:
            # A double-submitted form returns the first movement; it must never
            # credit the account twice.
            return self._confirmation(existing, created=False)

        self.ledger()
        row = self.row()
        row_id = row.id
        last_error: Exception | None = None

        for _attempt in range(BALANCE_ATTEMPTS):
            row = self.session.get(PaperAccount, row_id)
            if row is None:  # pragma: no cover - the FK keeps it alive
                raise PaperWalletError(
                    "the paper ledger disappeared while the wallet was updating it",
                    code="LEDGER_NOT_FOUND",
                    status_code=404,
                )
            previous_raw = float(row.balance)
            previous = money(previous_raw)
            if withdraw:
                available = self.withdrawable(previous)
                if value > available + 1e-9:
                    raise PaperWalletError(
                        (
                            f"only {available:,.2f} {self.currency} is withdrawable: "
                            "open positions reserve margin and a floating loss is "
                            "protected before a withdrawal"
                        ),
                        code="INSUFFICIENT_WITHDRAWABLE_FUNDS",
                        status_code=409,
                        detail={
                            "withdrawable": available,
                            "balance": previous,
                            "requested": value,
                        },
                    )
            resulting = money(previous_raw + signed)
            if resulting < 0:
                raise PaperWalletError(
                    (
                        f"a withdrawal of {value:,.2f} would overdraw the wallet: "
                        f"{previous:,.2f} is available"
                    ),
                    code="INSUFFICIENT_FUNDS",
                    status_code=409,
                    detail={"balance": previous, "requested": value},
                )

            entry = new_transaction(
                account_id=row.id,
                transaction_type=transaction_type,
                amount=signed,
                currency=row.currency,
                previous_balance=previous,
                resulting_balance=resulting,
                initiated_by=self.actor,
                description=description,
                idempotency_key=idempotency_key,
                detail={"virtual": True, "source": "paper-wallet"},
            )
            now = datetime.now(UTC)
            # Compare-and-set: the write only lands if the balance is still the
            # value this request read.  A lost race retries from the new value
            # instead of overwriting it (the classic lost-update overdraft).
            result = self.session.execute(
                update(PaperAccount)
                .where(
                    PaperAccount.id == row.id,
                    PaperAccount.balance == previous_raw,
                )
                .values(balance=resulting, last_activity_at=now, updated_at=now)
            )
            if result.rowcount != 1:
                self.session.rollback()
                continue
            self.session.add(entry)
            try:
                self.session.commit()
            except IntegrityError as exc:
                self.session.rollback()
                last_error = exc
                if idempotency_key:
                    existing = self.by_idempotency_key(idempotency_key)
                    if existing is not None:
                        return self._confirmation(existing, created=False)
                continue
            self.session.refresh(entry)
            logger.info(
                "Paper wallet movement recorded",
                extra={
                    "event": "paper_wallet_transaction",
                    "account": self.trading_account_id,
                    "type": transaction_type,
                    "amount": signed,
                    "resulting_balance": resulting,
                    "reference": entry.reference,
                },
            )
            self._publish_registry(row)
            return self._confirmation(entry, created=True)

        raise PaperWalletError(
            "the wallet was modified concurrently and the balance could not be "
            "updated safely; retry the request",
            code="CONCURRENT_MODIFICATION",
            status_code=409,
            detail={"reason": type(last_error).__name__} if last_error else {},
        )


    def _publish_registry(self, row: PaperAccount) -> None:
        """Write the wallet balance onto the registry row the console reads."""

        account_id = self.trading_account_id
        if not account_id:
            return
        account = self.session.get(TradingAccount, account_id)
        if account is None:  # pragma: no cover - guarded by the caller
            return
        account.last_balance = money(row.balance)
        account.last_equity = money(self.ledger().equity())
        account.last_margin_used = money(self.ledger().used_margin())
        account.last_snapshot_at = datetime.now(UTC)
        account.last_snapshot_note = (
            f"{PAPER_LABEL} wallet: virtual balance {money(row.balance):,.2f} "
            f"{self.currency}; no broker was contacted"
        )[:240]
        account.updated_at = datetime.now(UTC)
        self.session.commit()

    def _confirmation(
        self, entry: PaperTransaction, *, created: bool
    ) -> dict[str, Any]:
        payload = transaction_payload(entry)
        row = self.session.get(PaperAccount, entry.account_id)
        balance = money(row.balance) if row is not None else entry.resulting_balance
        return {
            "created": created,
            "confirmation": entry.reference,
            "transaction": payload,
            "wallet": {
                "account_id": self.trading_account_id,
                "paper_account_id": entry.account_id,
                "currency": entry.currency,
                "balance": balance,
                "withdrawable": self.withdrawable(balance),
                "virtual": True,
                "label": PAPER_LABEL,
            },
            "virtual": True,
            "label": PAPER_LABEL,
            "note": VIRTUAL_FUNDS_NOTE,
        }

    # --- reporting ------------------------------------------------------
    def engine_state(self) -> dict[str, Any] | None:
        account_id = self.trading_account_id
        if not account_id:
            return None
        engine = self.session.execute(
            select(TradingEngineRecord).where(
                TradingEngineRecord.account_id == account_id
            )
        ).scalars().first()
        if engine is None:
            return None
        return {
            "engine_id": engine.engine_id,
            "state": engine.state,
            "desired_state": engine.desired_state,
            "autonomous": str(engine.desired_state or "").upper() == "RUNNING",
            "error_state": engine.error_state or "",
            "heartbeat_at": _utc(engine.heartbeat_at).isoformat()
            if engine.heartbeat_at
            else None,
        }

    def summary(self, *, settle: bool = True) -> dict[str, Any]:
        """Everything the paper account panel shows, from this ledger alone."""

        if settle:
            self.ledger().settle()
        row = self.row()
        book = self.ledger().account_summary()
        totals = accounting_totals(self.session, row.id)
        name = (
            str(self._field("name") or "")
            or ("Paper sandbox" if self.is_sandbox else "Paper account")
        )
        engine = self.engine_state()
        withdrawable = self.withdrawable(book["balance"])
        reconciled = abs(totals["ledger_total"] - book["balance"]) < 0.01
        return {
            "account_id": self.trading_account_id,
            "paper_account_id": row.id,
            "account_name": name,
            "account_type": "PAPER",
            "execution_type": "PAPER",
            "owner_scope": self._field("owner_scope"),
            "account_status": self._field("status") or "verified",
            "is_enabled": self._field("is_enabled", True),
            "currency": book["currency"],
            "starting_balance": book["starting_balance"],
            "balance": book["balance"],
            "equity": book["equity"],
            "floating_pnl": book["floating_pnl"],
            "realised_pnl": book["realised_pnl"],
            "daily_pnl": book["daily_realised_pnl"],
            "used_margin": book["used_margin"],
            "free_margin": book["free_margin"],
            "margin_level": book["margin_level"],
            "withdrawable": withdrawable,
            "leverage": book["leverage"],
            "open_positions": book["open_positions"],
            "pending_orders": book["pending_orders"],
            "open_risk": book["open_risk"],
            "drawdown_pct": book["drawdown_pct"],
            "deposits_total": totals["deposits_total"],
            "withdrawals_total": totals["withdrawals_total"],
            "adjustments_total": totals["adjustments_total"],
            "trading_pnl": totals["trading_pnl"],
            "commissions_total": totals["commissions_total"],
            "swaps_total": totals["swaps_total"],
            "ledger_total": totals["ledger_total"],
            "ledger_reconciled": reconciled,
            "transactions_count": self.session.execute(
                select(func.count(PaperTransaction.id)).where(
                    PaperTransaction.account_id == row.id
                )
            ).scalar_one(),
            "autonomous": engine,
            "last_activity_at": _utc(row.last_activity_at).isoformat()
            if row.last_activity_at
            else None,
            "created_at": _utc(row.created_at).isoformat() if row.created_at else None,
            "virtual": True,
            "is_broker_balance": False,
            "label": PAPER_LABEL,
            "warning": VIRTUAL_FUNDS_NOTE,
            "note": (
                "Internal simulated execution ledger. No broker was contacted and "
                "no real money moved."
            ),
        }

    def reconcile(self) -> dict[str, Any]:
        """Balance versus the complete ledger, in both directions."""

        row = self.row()
        totals = accounting_totals(self.session, row.id)
        balance = money(row.balance)
        difference = money(balance - totals["ledger_total"])
        return {
            "account_id": self.trading_account_id,
            "paper_account_id": row.id,
            "balance": balance,
            "ledger_total": totals["ledger_total"],
            "difference": difference,
            "reconciled": abs(difference) < 0.01,
            "totals": totals,
            "currency": row.currency,
            "label": PAPER_LABEL,
            "virtual": True,
        }



    def positions(self) -> list[dict[str, Any]]:
        ledger = self.ledger()
        rows: list[dict[str, Any]] = []
        for position in ledger.positions():
            mark = ledger.mark(position.symbol, position.timeframe)
            unrealised = 0.0 if mark is None else ledger.unrealised(position, mark)
            rows.append(
                {
                    "id": position.id,
                    "signal_id": position.signal_id,
                    "strategy": position.strategy,
                    "symbol": position.symbol,
                    "timeframe": position.timeframe,
                    "direction": position.direction,
                    "lots": position.lots,
                    "entry_price": position.entry_price,
                    "stop_price": position.stop_price,
                    "target_price": position.target_price,
                    "risk_amount": position.risk_amount,
                    "bar_time": _utc(position.bar_time).isoformat()
                    if position.bar_time
                    else None,
                    "opened_at": _utc(position.opened_at).isoformat()
                    if position.opened_at
                    else None,
                    "mark_price": mark,
                    "unrealised_pnl": money(unrealised),
                    "status": position.status,
                    "margin_used": position.margin_used,
                    "commission": position.commission,
                    "swap": position.swap,
                    "slippage": position.slippage,
                    "label": position.label,
                    "virtual": True,
                }
            )
        return rows

    def orders(self, *, open_only: bool = False) -> list[dict[str, Any]]:
        query = select(PaperOrder).where(PaperOrder.account_id == self.row().id)
        if open_only:
            query = query.where(PaperOrder.status == "PENDING")
        rows = self.session.execute(query.order_by(PaperOrder.id.desc())).scalars().all()
        return [
            {
                "id": order.id,
                "client_order_id": order.client_order_id,
                "signal_id": order.signal_id,
                "strategy": order.strategy,
                "symbol": order.symbol,
                "timeframe": order.timeframe,
                "direction": order.direction,
                "order_type": order.order_type,
                "volume": order.volume,
                "requested_price": order.requested_price,
                "stop_price": order.stop_price,
                "target_price": order.target_price,
                "risk_amount": order.risk_amount,
                "status": order.status,
                "position_id": order.position_id,
                "created_at": _utc(order.created_at).isoformat()
                if order.created_at
                else None,
                "triggered_at": _utc(order.triggered_at).isoformat()
                if order.triggered_at
                else None,
                "label": order.label,
                "virtual": True,
            }
            for order in rows
        ]


    def trades(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.ledger().trades(limit=limit)
        return [
            {
                "id": trade.id,
                "position_id": trade.position_id,
                "symbol": trade.symbol,
                "timeframe": trade.timeframe,
                "direction": trade.direction,
                "lots": trade.lots,
                "entry_price": trade.entry_price,
                "exit_price": trade.exit_price,
                "stop_price": trade.stop_price,
                "target_price": trade.target_price,
                "opened_at": _utc(trade.opened_at).isoformat()
                if trade.opened_at
                else None,
                "closed_at": _utc(trade.closed_at).isoformat()
                if trade.closed_at
                else None,
                "pnl": trade.pnl,
                "r_multiple": trade.r_multiple,
                "exit_reason": trade.exit_reason,
                "commission": trade.commission,
                "swap": trade.swap,
                "slippage": trade.slippage,
                "label": trade.label,
                "note": trade.note,
                "virtual": True,
            }
            for trade in rows
        ]

    def performance(self) -> dict[str, Any]:
        """Metrics from this ledger's closed trades only — never a broker's."""

        account = self.row()
        rows = self.session.execute(
            select(PaperTrade, PaperPosition.strategy)
            .outerjoin(PaperPosition, PaperPosition.id == PaperTrade.position_id)
            .where(PaperTrade.account_id == account.id)
            .order_by(PaperTrade.closed_at.asc())
        ).all()

        class _TradeLike:
            def __init__(self, pnl: float, r: float) -> None:
                self.pnl = pnl
                self.r_multiple = r

        simplified = [
            _TradeLike(float(trade.pnl), float(trade.r_multiple)) for trade, _ in rows
        ]
        equity_curve: list[dict[str, Any]] = []
        running = float(account.starting_balance)
        for trade, _ in rows:
            running += float(trade.pnl)
            equity_curve.append(
                {
                    "timestamp": _utc(trade.closed_at).isoformat()
                    if trade.closed_at
                    else None,
                    "equity": money(running),
                }
            )
        if not equity_curve:
            equity_curve = [
                {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "equity": money(account.balance),
                }
            ]
        metrics = compute_metrics(
            trades=simplified,
            equity_curve=equity_curve,
            starting_balance=float(account.starting_balance),
            timeframe=(rows[-1][0].timeframe if rows else "H1"),
            bars=max(1, len(rows)),
            exposure_bars=0,
        )
        by_symbol: dict[str, dict[str, float]] = {}
        by_timeframe: dict[str, dict[str, float]] = {}
        by_strategy: dict[str, dict[str, float]] = {}
        for trade, strategy in rows:
            for bucket, key in (
                (by_symbol, trade.symbol),
                (by_timeframe, trade.timeframe),
                (by_strategy, strategy or "unknown"),
            ):
                entry = bucket.setdefault(str(key), {"trades": 0, "pnl": 0.0})
                entry["trades"] += 1
                entry["pnl"] = money(entry["pnl"] + float(trade.pnl))
        return {
            "account": self.summary(settle=False),
            "metrics": metrics,
            "by_symbol": by_symbol,
            "by_timeframe": by_timeframe,
            "by_strategy": by_strategy,
            "trades": len(rows),
            "label": PAPER_LABEL,
            "virtual": True,
            "note": "Forward paper-trading results only; backtests keep a separate ledger.",
        }


# --- one safe migration, shared by Alembic and the boot path ---------------


def _has_history(session: Session, row: PaperAccount) -> bool:
    """Whether a ledger row holds anything an operator would miss."""

    for model in (PaperPosition, PaperTrade, PaperOrder):
        count = session.execute(
            select(func.count(model.id)).where(model.account_id == row.id)
        ).scalar_one()
        if count:
            return True
    return abs(money(row.balance) - money(row.starting_balance)) >= 0.005


def _unique_account_name(session: Session, scope: str, base: str) -> str:
    name = base
    suffix = 2
    while session.execute(
        select(func.count(TradingAccount.id)).where(
            TradingAccount.owner_scope == scope,
            TradingAccount.name == name,
        )
    ).scalar_one():
        name = f"{base} {suffix}"
        suffix += 1
    return name[:64]


def _paper_connection(session: Session) -> BrokerConnection:
    row = session.execute(
        select(BrokerConnection).where(
            BrokerConnection.broker == "paper",
            BrokerConnection.environment == "demo",
        )
    ).scalars().first()
    if row is not None:
        return row
    name = "paper-demo"
    existing = session.execute(
        select(BrokerConnection).where(BrokerConnection.name == name)
    ).scalars().first()
    if existing is not None:
        name = f"paper-demo-{uuid.uuid4().hex[:6]}"
    row = BrokerConnection(
        id=str(uuid.uuid4()),
        name=name,
        broker="paper",
        environment="demo",
        status="configured",
        server="internal paper ledger",
    )
    session.add(row)
    session.flush()
    return row


def _adopt_ledger(session: Session, row: PaperAccount, config: Settings) -> str:
    """Turn a legacy sandbox ledger into a registered paper account, in place."""

    from app.strategies import DEFAULT_STRATEGY

    scope = str(config.owner_scope or "default").strip().lower()
    account = TradingAccount(
        id=str(uuid.uuid4()),
        broker_connection_id=_paper_connection(session).id,
        owner_scope=scope,
        name=_unique_account_name(session, scope, "Paper Account"),
        broker="paper",
        environment="demo",
        account_number=f"PAPER-{int(row.id):06d}",
        currency=row.currency,
        leverage=float(config.paper_default_leverage),
        status="verified",
        is_enabled=True,
        execution_mode="paper",
        strategy_key=DEFAULT_STRATEGY,
        risk_profile="default",
        symbols=list(config.symbol_list),
        timeframes=list(config.timeframe_list),
        settings={
            "paper_starting_balance": money(row.starting_balance),
            "migrated_from_sandbox": True,
        },
        verification_detail=(
            "internal paper ledger adopted during migration; no broker verification "
            "is applicable"
        ),
    )
    session.add(account)
    session.flush()
    engine = session.execute(
        select(TradingEngineRecord).where(TradingEngineRecord.account_id == account.id)
    ).scalars().first()
    if engine is None:
        session.add(
            TradingEngineRecord(
                engine_id=str(uuid.uuid4()),
                account_id=account.id,
                state="STOPPED",
                desired_state="STOPPED",
                strategy_key=DEFAULT_STRATEGY,
                risk_profile="default",
                symbols=list(account.symbols),
                timeframes=list(account.timeframes),
                config={},
            )
        )
    row.trading_account_id = account.id
    row.last_activity_at = row.last_activity_at or datetime.now(UTC)
    session.flush()
    return account.id


def migrate_paper_ledgers(
    session: Session, config: Settings | None = None
) -> dict[str, Any]:
    """Make every paper ledger a proper account without losing a row.

    * every ledger, old or new, gets its ``INITIAL_CAPITAL`` evidence once;
    * a legacy sandbox that holds history is adopted into the account registry
      **in place** (``trading_account_id`` is set), so its trades, positions and
      balance stay with it;
    * an empty sandbox is left as the deployment sandbox.

    Idempotent: run it on every boot.  It never deletes a trade, position or
    ledger entry and never rewrites a balance.
    """

    cfg = config or settings
    ensured = 0
    adopted: list[str] = []
    rows = list(
        session.execute(select(PaperAccount).order_by(PaperAccount.id)).scalars().all()
    )
    for row in rows:
        if _ensure_initial_capital(session, row, actor="migration", commit=False):
            ensured += 1
    session.commit()

    sandboxes = [row for row in rows if not row.trading_account_id]
    existing_paper_accounts = int(
        session.execute(
            select(func.count(TradingAccount.id)).where(
                (TradingAccount.broker == "paper")
                | (TradingAccount.execution_mode == "paper")
            )
        ).scalar_one()
    )
    #: The deployment sandbox is the legacy paper account.  Adopt the one
    #: canonical row when it is the only sandbox and no paper account exists yet
    #: — even with no trades — so the operator keeps one $5,000 account rather
    #: than discovering a second, duplicate one.  If several sandboxes exist, only
    #: one that holds history is adopted; empty duplicates stay sandboxes.
    for row in sandboxes:
        if existing_paper_accounts:
            break
        if len(sandboxes) == 1 or _has_history(session, row):
            adopted.append(_adopt_ledger(session, row, cfg))
            break

    if ensured or adopted:
        session.commit()
        logger.info(
            "Paper ledgers migrated",
            extra={
                "event": "paper_ledgers_migrated",
                "initial_capital_written": ensured,
                "adopted": len(adopted),
            },
        )
    return {"initial_capital_written": ensured, "adopted_account_ids": adopted}

