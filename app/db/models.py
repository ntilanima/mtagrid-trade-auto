"""SQLAlchemy 2 models for MtaaGrid Auto.

All simulated money movement is recorded with an explicit ``PAPER`` label.
There is no model for live orders, fills or account funding.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class CandleRecord(Base):
    __tablename__ = "candles"
    __table_args__ = (
        UniqueConstraint("symbol", "timeframe", "timestamp", name="uq_candle_bar"),
        Index("ix_candle_lookup", "symbol", "timeframe", "timestamp"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    timeframe: Mapped[str] = mapped_column(String(8), index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(32), index=True)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )


class SignalRecord(Base):
    __tablename__ = "signals"
    __table_args__ = (
        UniqueConstraint(
            "strategy", "symbol", "timeframe", "bar_time", name="uq_signal_bar"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy: Mapped[str] = mapped_column(String(64), index=True)
    #: Which version of that strategy produced the row. A later logic change
    #: must not rewrite the meaning of a historical signal.
    strategy_version: Mapped[str] = mapped_column(
        String(24), nullable=False, default="", server_default=""
    )
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    direction: Mapped[str] = mapped_column(String(8))
    bar_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entry_price: Mapped[float] = mapped_column(Float)
    stop_price: Mapped[float] = mapped_column(Float)
    target_price: Mapped[float] = mapped_column(Float)
    reward_risk: Mapped[float] = mapped_column(Float)
    atr: Mapped[float] = mapped_column(Float, default=0.0)
    rsi: Mapped[float] = mapped_column(Float, default=0.0)
    adx: Mapped[float] = mapped_column(Float, default=0.0)
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    gate_codes: Mapped[list] = mapped_column(JSON, default=list)
    risk_lots: Mapped[float] = mapped_column(Float, default=0.0)
    risk_amount: Mapped[float] = mapped_column(Float, default=0.0)
    mode: Mapped[str] = mapped_column(String(16), default="research")
    execution: Mapped[str] = mapped_column(String(32), default="NONE")
    data_source: Mapped[str] = mapped_column(String(32), default="unknown")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )


class BacktestRun(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    data_source: Mapped[str] = mapped_column(String(32), default="unknown")
    bars: Mapped[int] = mapped_column(Integer, default=0)
    starting_balance: Mapped[float] = mapped_column(Float, default=0.0)
    spread_pips: Mapped[float] = mapped_column(Float, default=0.0)
    commission_per_lot: Mapped[float] = mapped_column(Float, default=0.0)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    equity_curve: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="COMPLETED")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )

    trades: Mapped[list["BacktestTrade"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class BacktestTrade(Base):
    __tablename__ = "backtest_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("backtest_runs.id", ondelete="CASCADE"), index=True
    )
    direction: Mapped[str] = mapped_column(String(8))
    entry_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    exit_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entry_price: Mapped[float] = mapped_column(Float)
    exit_price: Mapped[float] = mapped_column(Float)
    stop_price: Mapped[float] = mapped_column(Float)
    target_price: Mapped[float] = mapped_column(Float)
    lots: Mapped[float] = mapped_column(Float)
    pnl: Mapped[float] = mapped_column(Float)
    r_multiple: Mapped[float] = mapped_column(Float)
    fees: Mapped[float] = mapped_column(Float, default=0.0)
    exit_reason: Mapped[str] = mapped_column(String(24))
    label: Mapped[str] = mapped_column(String(24), default="PAPER_BACKTEST")

    run: Mapped[BacktestRun] = relationship(back_populates="trades")


class PaperAccount(Base):
    __tablename__ = "paper_accounts"
    __table_args__ = (
        #: Many NULLs (the deployment sandbox) but only one ledger per registered
        #: account: two engines can never trade the same simulated money.
        Index("ix_paper_accounts_trading_account", "trading_account_id", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: The trading account this ledger belongs to. ``NULL`` is the deployment
    #: sandbox (`/api/paper/*` with no account), which is why the unique index
    #: tolerates many NULLs and only one row per real account.
    trading_account_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    starting_balance: Mapped[float] = mapped_column(Float)
    balance: Mapped[float] = mapped_column(Float)
    label: Mapped[str] = mapped_column(String(16), default="PAPER")
    #: Last deposit, withdrawal, fill or settlement that touched this ledger.
    #: ``NULL`` means the ledger has never been active, not "now".
    last_activity_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class PaperPosition(Base):
    __tablename__ = "paper_positions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("paper_accounts.id", ondelete="CASCADE"), index=True
    )
    signal_id: Mapped[int | None] = mapped_column(
        ForeignKey("signals.id", ondelete="SET NULL"), nullable=True
    )
    strategy: Mapped[str] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    direction: Mapped[str] = mapped_column(String(8))
    lots: Mapped[float] = mapped_column(Float)
    entry_price: Mapped[float] = mapped_column(Float)
    stop_price: Mapped[float] = mapped_column(Float)
    target_price: Mapped[float] = mapped_column(Float)
    risk_amount: Mapped[float] = mapped_column(Float)
    bar_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    status: Mapped[str] = mapped_column(String(16), default="OPEN")
    label: Mapped[str] = mapped_column(String(16), default="PAPER")
    #: Simulated costs attributed to this position. They are stored, not
    #: reconstructed at read time, so a trade can be audited after settings
    #: change.
    commission: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    swap: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    slippage: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    margin_used: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    initial_lots: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")


class PaperTrade(Base):
    __tablename__ = "paper_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("paper_accounts.id", ondelete="CASCADE"), index=True
    )
    position_id: Mapped[int | None] = mapped_column(
        ForeignKey("paper_positions.id", ondelete="SET NULL"), nullable=True
    )
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    direction: Mapped[str] = mapped_column(String(8))
    lots: Mapped[float] = mapped_column(Float)
    entry_price: Mapped[float] = mapped_column(Float)
    exit_price: Mapped[float] = mapped_column(Float)
    stop_price: Mapped[float] = mapped_column(Float)
    target_price: Mapped[float] = mapped_column(Float)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    pnl: Mapped[float] = mapped_column(Float)
    r_multiple: Mapped[float] = mapped_column(Float, default=0.0)
    exit_reason: Mapped[str] = mapped_column(String(24))
    label: Mapped[str] = mapped_column(String(16), default="PAPER")
    note: Mapped[str] = mapped_column(Text, default="Simulated fill; no broker involved.")
    commission: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    swap: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    slippage: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")


class PaperOrder(Base):
    """A simulated pending order (limit or stop) on one paper account.

    The row is the book: :meth:`app.paper.ledger.PaperLedger.settle` sweeps it
    against stored bars.  It is never sent to a broker, and its status values
    use the same vocabulary as :class:`app.broker.models.OrderStatus`.
    """

    __tablename__ = "paper_orders"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "client_order_id", name="uq_paper_order_client_id"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("paper_accounts.id", ondelete="CASCADE"), index=True
    )
    client_order_id: Mapped[str] = mapped_column(String(128), index=True)
    signal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    strategy: Mapped[str] = mapped_column(String(64), default="")
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    direction: Mapped[str] = mapped_column(String(8))
    order_type: Mapped[str] = mapped_column(String(12))
    volume: Mapped[float] = mapped_column(Float)
    requested_price: Mapped[float] = mapped_column(Float)
    stop_price: Mapped[float] = mapped_column(Float, default=0.0)
    target_price: Mapped[float] = mapped_column(Float, default=0.0)
    risk_amount: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    position_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    triggered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    label: Mapped[str] = mapped_column(String(16), default="PAPER")


class PaperTransaction(Base):
    """One immutable entry in a paper account's virtual financial ledger.

    The wallet is the only writer of deposits, withdrawals and adjustments; the
    paper execution ledger writes the P&L, commission and swap components of a
    closed trade.  Every entry carries the balance before and after it, so the
    account's balance is always reproducible from the ledger alone:

        balance == starting_balance + SUM(amount of completed entries)

    The row is append-only.  ``before_update``/``before_delete`` raising is a
    structural guard, not a convention: a correction is a new ``ADJUSTMENT`` or
    ``CORRECTION`` row, never an edit of a completed one.
    """

    __tablename__ = "paper_transactions"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "reference", name="uq_paper_transaction_reference"
        ),
        UniqueConstraint(
            "account_id", "idempotency_key", name="uq_paper_transaction_idempotency"
        ),
        Index("ix_paper_transactions_lookup", "account_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transaction_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    #: Human-readable, unique within the account: ``PTX-20261211-1A2B3C4D``.
    reference: Mapped[str] = mapped_column(String(48), index=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("paper_accounts.id", ondelete="RESTRICT"), index=True
    )
    #: ``INITIAL_CAPITAL`` | ``DEPOSIT`` | ``WITHDRAWAL`` | ``ADJUSTMENT`` |
    #: ``CORRECTION`` | ``TRADE_PNL`` | ``COMMISSION`` | ``SWAP``.
    transaction_type: Mapped[str] = mapped_column(String(24), index=True)
    #: Signed in the account currency: credits positive, debits negative.
    amount: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    previous_balance: Mapped[float] = mapped_column(Float)
    resulting_balance: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="COMPLETED")
    initiated_by: Mapped[str] = mapped_column(String(64), default="operator")
    description: Mapped[str] = mapped_column(Text, default="")
    #: Optional operator-supplied key making a double-submitted form idempotent.
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: Links the P&L/commission/swap entries a single close produced.
    group_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    related_position_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    related_trade_id: Mapped[int | None] = mapped_column(
        ForeignKey("paper_trades.id", ondelete="SET NULL"), nullable=True
    )
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    label: Mapped[str] = mapped_column(String(16), default="PAPER")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, index=True
    )


class ImmutableLedgerError(RuntimeError):
    """A completed financial ledger entry was about to be changed or deleted."""


@event.listens_for(PaperTransaction, "before_update")
def _paper_transaction_is_append_only(  # noqa: ANN001 - SQLAlchemy signature
    _mapper, _connection, target: PaperTransaction
) -> None:
    raise ImmutableLedgerError(
        f"paper transaction {target.reference or target.transaction_id} is immutable: "
        "record an ADJUSTMENT or CORRECTION entry instead of editing it"
    )


@event.listens_for(PaperTransaction, "before_delete")
def _paper_transaction_cannot_be_deleted(  # noqa: ANN001 - SQLAlchemy signature
    _mapper, _connection, target: PaperTransaction
) -> None:
    raise ImmutableLedgerError(
        f"paper transaction {target.reference or target.transaction_id} is immutable: "
        "a completed financial entry is never deleted"
    )


class ExecutionRecord(Base):
    """Idempotency key and audit trail for a real broker order.

    The row is committed *before* the broker is contacted, so a timeout, a
    retry or an application restart cannot submit the same signal twice: the
    unique ``(broker, client_order_id)`` constraint rejects the duplicate at
    the database, not in an in-memory set that a restart would forget.
    """

    __tablename__ = "execution_records"
    __table_args__ = (
        UniqueConstraint("broker", "client_order_id", name="uq_execution_order"),
        Index("ix_execution_lookup", "broker", "client_order_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: The trading account this order belongs to. NULL on rows written before
    #: accounts existed; the M4 engine writes it so reconciliation can be
    #: scoped to one account rather than one broker.
    account_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    client_order_id: Mapped[str] = mapped_column(String(64), index=True)
    broker: Mapped[str] = mapped_column(String(16), index=True)
    signal_id: Mapped[str] = mapped_column(String(64), default="")
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    side: Mapped[str] = mapped_column(String(8), default="")
    order_type: Mapped[str] = mapped_column(String(8), default="market")
    volume: Mapped[float] = mapped_column(Float, default=0.0)
    stop_price: Mapped[float] = mapped_column(Float, default=0.0)
    target_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True, default="submitted")
    broker_order_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    filled_volume: Mapped[float] = mapped_column(Float, default=0.0)
    average_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: Realised money as the broker reported it. NULL means "not reported",
    #: which the console renders as an em dash rather than a zero.
    commission: Mapped[float | None] = mapped_column(Float, nullable=True)
    swap: Mapped[float | None] = mapped_column(Float, nullable=True)
    profit: Mapped[float | None] = mapped_column(Float, nullable=True)
    code: Mapped[str] = mapped_column(String(32), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(8), default="demo")
    request: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class ExecutionEvent(Base):
    """One immutable step in the life of one broker order.

    ``execution_records`` holds the current state of an order; this table holds
    the path that produced it.  A signal rejected by the risk gate, retried on
    the next bar and then filled is one ledger row but several events, which is
    what the Execution Centre renders.

    Append-only: nothing here is updated or deleted, and ``id`` is the ordering
    key.  ``detail`` carries the broker's own numbers (filled volume, average
    price, position id) so a later reconciliation can be matched by evidence
    rather than by inference.
    """

    __tablename__ = "execution_events"
    __table_args__ = (
        Index("ix_execution_events_order", "broker", "client_order_id", "id"),
        Index("ix_execution_events_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    client_order_id: Mapped[str] = mapped_column(String(64), index=True)
    broker: Mapped[str] = mapped_column(String(16), index=True)
    stage: Mapped[str] = mapped_column(String(20), index=True)
    outcome: Mapped[str] = mapped_column(String(12), default="info")
    symbol: Mapped[str] = mapped_column(String(16), default="")
    side: Mapped[str] = mapped_column(String(8), default="")
    code: Mapped[str] = mapped_column(String(32), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )


class TrackedPosition(Base):
    """A broker position as reconciliation has observed it.

    Rows are written by the position tracker, never by the strategy.  They
    record what the broker reported, so a closed position can be attributed
    to a broker and a day instead of disappearing without a trace.
    """

    __tablename__ = "tracked_positions"
    __table_args__ = (
        UniqueConstraint("broker", "position_id", name="uq_tracked_position"),
        Index("ix_tracked_open", "broker", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )
    broker: Mapped[str] = mapped_column(String(16), index=True)
    position_id: Mapped[str] = mapped_column(String(32), index=True)
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    side: Mapped[str] = mapped_column(String(8))
    volume_initial: Mapped[float] = mapped_column(Float, default=0.0)
    volume_open: Mapped[float] = mapped_column(Float, default=0.0)
    entry_price: Mapped[float] = mapped_column(Float, default=0.0)
    stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    target_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    opened_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String(8), default="open")
    closed_volume: Mapped[float] = mapped_column(Float, default=0.0)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    realised_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AccountDailyState(Base):
    """One trading day of one account, from the account's own broker facts.

    ``broker_daily_state`` is keyed by broker, which is fine for a single-account
deployment and wrong for a platform: two cTrader accounts share a broker name but
not a balance.  This table is the per-account equivalent, and it is the reason the
loss limits can be exact across a day boundary.

    ``opening_balance`` is captured on the first observation of the day and never
    rewritten.  ``high_water_equity`` is the drawdown reference the broker does not
    publish, so it is persisted here across ticks.
    """

    __tablename__ = "account_daily_state"
    __table_args__ = (
        UniqueConstraint("account_id", "trading_day", name="uq_account_daily"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    trading_day: Mapped[date] = mapped_column(Date, index=True)
    opening_balance: Mapped[float] = mapped_column(Float, default=0.0)
    opening_equity: Mapped[float] = mapped_column(Float, default=0.0)
    #: Highest equity the engine has observed for this account today.
    high_water_equity: Mapped[float] = mapped_column(Float, default=0.0)
    #: Realised P&L the engine attributed to this account today (broker deals).
    realised_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    trades_closed: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_losses: Mapped[int] = mapped_column(Integer, default=0)
    #: Policy codes that fired today, with the message that explains each one.
    policy_state: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class BrokerDailyState(Base):
    """The day's opening balance, so realised P&L is a broker fact.

    ``realised_pnl`` is ``balance - opening_balance``: a broker balance only
    moves when a position closes, so this is realised P&L without having to
    invent an exit price for a position the broker closed on its own.
    """

    __tablename__ = "broker_daily_state"
    __table_args__ = (
        UniqueConstraint("broker", "day", name="uq_broker_daily"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    broker: Mapped[str] = mapped_column(String(16), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    opening_balance: Mapped[float] = mapped_column(Float, default=0.0)
    opening_equity: Mapped[float] = mapped_column(Float, default=0.0)
    #: Highest equity seen today; drawdown is measured from it.
    peak_equity: Mapped[float] = mapped_column(Float, default=0.0)
    realised_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class BrokerEquitySnapshot(Base):
    """One *observed* equity reading for one account.

    A broker balance moves for reasons this application never sees — deposits,
    withdrawals, deals placed in the terminal by hand, corporate actions — so a
    broker equity curve cannot be rebuilt from closed trades the way the paper
    curve is. It has to be recorded as it is observed, and that is exactly what
    this row is: a reading, not an inference.
    """

    __tablename__ = "broker_equity_snapshots"
    __table_args__ = (
        Index("ix_broker_equity_lookup", "broker", "environment", "captured_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    broker: Mapped[str] = mapped_column(String(16), index=True)
    #: demo or live. Kept on the row so a demo reading can never be drawn on a
    #: live account's curve.
    environment: Mapped[str] = mapped_column(String(8), default="demo")
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, index=True
    )
    balance: Mapped[float] = mapped_column(Float, default=0.0)
    equity: Mapped[float] = mapped_column(Float, default=0.0)
    #: ``None`` when the broker did not publish free/used margin.
    margin_used: Mapped[float | None] = mapped_column(Float, nullable=True)


class ExecutionControl(Base):
    """Durable kill switch and daily trade counter.

    Both facts must survive a restart: an operator who halts trading expects it
    to stay halted after ``systemctl restart``, and the MAX_DAILY_TRADES cap is
    not a real cap if a reboot resets the counter.  One row per scope (the
    deployment-wide ``global`` scope, or a broker name for a per-broker cap).
    """

    __tablename__ = "execution_control"
    __table_args__ = (
        UniqueConstraint("scope", name="uq_execution_control_scope"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: ``global``, a broker name, or ``account:<uuid>`` (M5).  64 characters so
    #: an account scope fits with room to spare.
    scope: Mapped[str] = mapped_column(String(64), index=True)
    halted: Mapped[bool] = mapped_column(Boolean, default=False)
    halt_reason: Mapped[str] = mapped_column(String(200), default="")
    halted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    trades_today: Mapped[int] = mapped_column(Integer, default=0)
    day: Mapped[date | None] = mapped_column(Date, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class AppSetting(Base):
    """One runtime-configurable setting group, stored as JSON.

    Only settings an operator may change live in this table. Deployment safety
    controls (trading mode, live flags, credentials) are deliberately absent:
    they stay in the environment, where a database compromise cannot re-arm
    trading.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class SettingsAudit(Base):
    """Append-only record of configuration changes.

    ``old_value``/``new_value`` are redacted JSON: sensitive keys are replaced
    before the row is written, so an audit export can be shared safely.
    """

    __tablename__ = "settings_audit"
    __table_args__ = (
        Index("ix_settings_audit_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    setting: Mapped[str] = mapped_column(String(96), index=True)
    old_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    new_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    actor: Mapped[str] = mapped_column(String(64), default="operator")
    source: Mapped[str] = mapped_column(String(32), default="api")
    validation: Mapped[str] = mapped_column(String(16), default="ok")
    detail: Mapped[str] = mapped_column(String(240), default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )


# ---------------------------------------------------------------------------
# Multi-account platform (M1)
#
# The models below are the platform's identity layer. They are deliberately
# separate from the broker adapters: an account is a durable record with its own
# credentials, environment, configuration scope and engine registration, so
# adding one is a data operation rather than a code change.
# ---------------------------------------------------------------------------


class BrokerConnection(Base):
    """One broker endpoint for one environment.

    ``broker`` is the adapter family (``ctrader`` or ``mt5``) and
    ``environment`` is the broker-side account type (``demo`` or ``live``).
    They are part of the identity, so a demo endpoint can never be reused for a
    live account by editing a field: that is a different connection row.

    No credential is stored here. Secrets live, encrypted, in
    :class:`AccountCredential`; this row holds only non-secret endpoint detail
    (host, server name, gateway URL) that an operator may read back.
    """

    __tablename__ = "broker_connections"
    __table_args__ = (
        UniqueConstraint("name", name="uq_broker_connection_name"),
        Index("ix_broker_connection_env", "broker", "environment"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), index=True)
    broker: Mapped[str] = mapped_column(String(16), index=True)
    environment: Mapped[str] = mapped_column(String(8), index=True)
    #: ``configured`` until a verification proves otherwise. A connection test
    #: is not execution authorisation, so this never implies orders are allowed.
    status: Mapped[str] = mapped_column(String(16), default="configured")
    #: Broker server / host name (e.g. ``demo.ctraderapi.com``).
    server: Mapped[str] = mapped_column(String(120), default="")
    #: MT5 gateway base URL, when this connection is served by the Windows host.
    gateway_url: Mapped[str] = mapped_column(String(200), default="")
    #: Non-secret adapter settings (ports, symbol suffix, magic number, ...).
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class TradingAccount(Base):
    """One funded trading account, identified by a UUID.

    Isolation is structural, not conventional:

    * ``broker`` + ``environment`` decide which adapter family and which
      broker-side identity the account belongs to;
    * ``owner_scope`` partitions ownership so a lookup outside the caller's
      scope returns nothing;
    * ``is_deleted`` is a soft delete, because orders, positions and audit rows
      reference the account and must keep resolving after it is retired.

    ``live_trading_authorised`` is never set by an ordinary update: only the
    dedicated authorisation workflow may change it, and that workflow records an
    actor and a timestamp.
    """

    __tablename__ = "trading_accounts"
    __table_args__ = (
        UniqueConstraint("owner_scope", "name", name="uq_trading_account_name"),
        Index("ix_trading_account_env", "broker", "environment"),
        Index("ix_trading_account_owner", "owner_scope", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    broker_connection_id: Mapped[str] = mapped_column(
        ForeignKey("broker_connections.id", ondelete="RESTRICT"), index=True
    )
    owner_scope: Mapped[str] = mapped_column(String(64), default="default", index=True)
    name: Mapped[str] = mapped_column(String(64), index=True)
    broker: Mapped[str] = mapped_column(String(16), index=True)
    environment: Mapped[str] = mapped_column(String(8), index=True)
    #: The broker's own account number. Masked in every API response.
    account_number: Mapped[str] = mapped_column(String(64), default="")
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    leverage: Mapped[float] = mapped_column(Float, default=0.0)
    #: ``registered`` | ``verification_pending`` | ``verified`` | ``disabled`` |
    #: ``deleted``. Verification is reported, never assumed.
    status: Mapped[str] = mapped_column(String(24), default="registered", index=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    #: What an engine for this account may do: ``disabled`` | ``paper`` |
    #: ``demo`` | ``live``. ``live`` additionally requires authorisation.
    execution_mode: Mapped[str] = mapped_column(String(8), default="disabled")
    #: ``not_requested`` | ``requested`` | ``refused`` | ``authorised`` |
    #: ``revoked``. The money path also needs the deployment to permit live
    #: trading, which it does not in this build.
    live_authorisation_state: Mapped[str] = mapped_column(
        String(16), default="not_requested"
    )
    live_trading_authorised: Mapped[bool] = mapped_column(Boolean, default=False)
    live_authorised_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    live_authorised_by: Mapped[str] = mapped_column(String(64), default="")
    #: The registered default. A stored key that the registry does not know fails
    #: the moment an engine is built, so the placeholder must never drift from
    #: ``DEFAULT_STRATEGY`` — ``tests/test_strategy_keys.py`` guards that.
    strategy_key: Mapped[str] = mapped_column(String(64), default="ema_trend_rsi_adx")
    risk_profile: Mapped[str] = mapped_column(String(64), default="default")
    symbols: Mapped[list] = mapped_column(JSON, default=list)
    timeframes: Mapped[list] = mapped_column(JSON, default=list)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verification_detail: Mapped[str] = mapped_column(String(240), default="")
    #: Last money reading the broker actually published. NULL means "not
    #: reported", which is a different fact from zero.
    last_balance: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_equity: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_margin_used: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_snapshot_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Nullable on purpose: an existing database must be able to gain this
    #: column in place (see app/db/bootstrap.py) rather than be quarantined.
    last_snapshot_note: Mapped[str | None] = mapped_column(
        String(240), nullable=True, default=""
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AccountCredential(Base):
    """The encrypted credential blob for exactly one account.

    ``ciphertext`` is produced by :class:`app.credentials.CredentialCipher` and
    is never selected into an API response. ``fields`` stores the *names* of the
    fields that are present so the console can say "password set, token missing"
    without ever holding a value.
    """

    __tablename__ = "account_credentials"
    __table_args__ = (
        UniqueConstraint("account_id", name="uq_account_credential_account"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("trading_accounts.id", ondelete="CASCADE"), index=True
    )
    ciphertext: Mapped[str] = mapped_column(Text)
    #: Rotation bookkeeping: which format wrote this row.
    key_version: Mapped[int] = mapped_column(Integer, default=1)
    fields: Mapped[list] = mapped_column(JSON, default=list)
    #: ``****abcd`` of the primary secret, for operator recognition only.
    hint: Mapped[str] = mapped_column(String(32), default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class TradingEngineRecord(Base):
    """Durable registration of one account's trading engine.

    M1 registers the engine and records its declared configuration. M4 adds the
    supervisor that drives ``state``, ``heartbeat_at`` and recovery. The unique
    ``account_id`` is what makes "one engine per account" a database fact rather
    than a convention.
    """

    __tablename__ = "trading_engine_records"
    __table_args__ = (
        UniqueConstraint("account_id", name="uq_engine_account"),
    )

    engine_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("trading_accounts.id", ondelete="CASCADE"), index=True
    )
    #: STOPPED | STARTING | RUNNING | PAUSED | STOPPING | ERROR | RECOVERING
    state: Mapped[str] = mapped_column(String(16), default="STOPPED", index=True)
    #: The registered default. A stored key that the registry does not know fails
    #: the moment an engine is built, so the placeholder must never drift from
    #: ``DEFAULT_STRATEGY`` — ``tests/test_strategy_keys.py`` guards that.
    strategy_key: Mapped[str] = mapped_column(String(64), default="ema_trend_rsi_adx")
    risk_profile: Mapped[str] = mapped_column(String(64), default="default")
    symbols: Mapped[list] = mapped_column(JSON, default=list)
    timeframes: Mapped[list] = mapped_column(JSON, default=list)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_market_data_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_execution_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_state: Mapped[str] = mapped_column(String(200), default="")

    # --- supervision (M4) ---------------------------------------------
    #: What the operator asked for. ``state`` is what the process is doing; the
    #: two are separate so a crash can be told apart from a deliberate stop.
    desired_state: Mapped[str] = mapped_column(
        String(16), default="STOPPED", server_default="STOPPED", index=True
    )
    #: ``host:pid`` of the process that currently owns this engine. A record with
    #: another owner is not ours to run.
    owner: Mapped[str] = mapped_column(
        String(96), default="", server_default="", index=True
    )
    pause_reason: Mapped[str] = mapped_column(
        String(200), default="", server_default=""
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    stopped_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_tick_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ticks: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    orders_submitted: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    orders_rejected: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    last_error: Mapped[str] = mapped_column(
        String(240), default="", server_default=""
    )
    reconcile_status: Mapped[str] = mapped_column(
        String(240), default="", server_default=""
    )
    reconciled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    peak_equity: Mapped[float | None] = mapped_column(Float, nullable=True)
    interval_seconds: Mapped[int] = mapped_column(
        Integer, default=60, server_default="60"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )



class ConfigurationEntry(Base):
    """A *partial* settings document at one scope.

    Missing keys inherit from the layer above, which is why a whole section is
    never copied per account: an unset field must keep following the global
    policy rather than freezing it at the value it had on the day the account
    was created.
    """

    __tablename__ = "configuration_entries"
    __table_args__ = (
        UniqueConstraint(
            "scope_type", "scope_id", "section", name="uq_configuration_scope"
        ),
        Index("ix_configuration_lookup", "scope_type", "scope_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: global | broker | account | engine | strategy
    scope_type: Mapped[str] = mapped_column(String(16), index=True)
    #: ``*`` for the global scope, otherwise the broker/account/engine/strategy id.
    scope_id: Mapped[str] = mapped_column(String(64), index=True)
    section: Mapped[str] = mapped_column(String(32), index=True)
    values: Mapped[dict] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class ConfigurationRevision(Base):
    """Append-only history of a configuration scope.

    A rollback writes a *new* revision carrying the old values; rows are never
    updated or deleted, so the audit trail of "who changed what, when, and what
    it was before" is complete.
    """

    __tablename__ = "configuration_revisions"
    __table_args__ = (
        Index(
            "ix_configuration_revision_lookup",
            "scope_type",
            "scope_id",
            "section",
            "version",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope_type: Mapped[str] = mapped_column(String(16), index=True)
    scope_id: Mapped[str] = mapped_column(String(64), index=True)
    section: Mapped[str] = mapped_column(String(32), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    #: ``None`` records a reset (no explicit values remain at this scope).
    values: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: update | reset | rollback
    action: Mapped[str] = mapped_column(String(16), default="update")
    actor: Mapped[str] = mapped_column(String(64), default="operator")
    source: Mapped[str] = mapped_column(String(32), default="api")
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, index=True
    )


class User(Base):
    """One operator of this deployment.

    A user is *identity*, not authority: the platform's trading restrictions come
    from the process environment, and no role here can enable live trading. The
    role only decides who may change configuration and start engines.

    ``password_hash`` is a self-describing scrypt string (see
    ``app/auth/passwords.py``); it is never returned by an API response and never
    written to a log.
    """

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("owner_scope", "email", name="uq_user_email"),
        Index("ix_user_scope", "owner_scope", "is_active"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_scope: Mapped[str] = mapped_column(String(64), default="default", index=True)
    email: Mapped[str] = mapped_column(String(190), index=True)
    display_name: Mapped[str] = mapped_column(String(80), default="")
    #: viewer | operator | admin. Authority is enforced by the auth middleware.
    role: Mapped[str] = mapped_column(String(16), default="viewer")
    password_hash: Mapped[str] = mapped_column(Text, default="")
    #: Telegram delivery address for a verification code. It is an address, never
    #: a credential: holding it lets nobody sign in.
    telegram_chat_id: Mapped[str] = mapped_column(
        String(64), default="", server_default=""
    )
    telegram_username: Mapped[str] = mapped_column(
        String(64), default="", server_default=""
    )
    #: The phone number typed at sign-up (international format, digits only).
    #: The number Telegram shares must match it before the link completes.
    phone: Mapped[str] = mapped_column(String(24), default="", server_default="")
    #: The phone number the person shared with the auth bot (Telegram's
    #: request-contact button). Stored so linking is by phone, not just a chat id;
    #: masked in every API response.
    telegram_phone: Mapped[str] = mapped_column(
        String(32), default="", server_default=""
    )
    #: False until the one-time Telegram code is entered. ``server_default`` is
    #: true so an account created before verification existed is grandfathered
    #: rather than locked out; a self-registered account is written with ``False``
    #: explicitly. Verification is identity, not authority: it never enables
    #: trading, which the process environment decides.
    is_verified: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=true()
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class DeviceRegistration(Base):
    """One phone/tablet browser/app registration, revocable on its own.

    A lost phone must be one row to revoke, not a password change that logs the
    operator out everywhere. ``fingerprint`` is a client-supplied, non-secret
    label (a device id), unique per user so a reinstall does not multiply rows.
    """

    __tablename__ = "device_registrations"
    __table_args__ = (
        UniqueConstraint("user_id", "fingerprint", name="uq_device_fingerprint"),
        Index("ix_device_user", "user_id", "is_revoked"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80), default="")
    #: android | ios | web | cli | server
    platform: Mapped[str] = mapped_column(String(16), default="web")
    fingerprint: Mapped[str] = mapped_column(String(120))
    is_revoked: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )


class AuthSession(Base):
    """A refresh-token lineage. Only the hash is stored.

    Rotation writes a new row and stamps ``rotated_at`` on the old one, so a
    replayed refresh token is detectable rather than silently accepted: if a
    rotated row is presented again, every session in its lineage is revoked.
    """

    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index("ix_auth_session_user", "user_id", "revoked_at"),
        Index("ix_auth_session_expiry", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    device_id: Mapped[str | None] = mapped_column(
        ForeignKey("device_registrations.id", ondelete="SET NULL"), nullable=True
    )
    #: SHA-256 of the opaque refresh token. The token itself is never stored.
    refresh_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: ``login`` | ``refresh`` | ``operator`` — how the lineage started.
    origin: Mapped[str] = mapped_column(String(24), default="login")

class AuthVerification(Base):
    """One one-time Telegram code issued to a user.

    Only a SHA-256 of the code is stored: a database compromise must not be
    enough to complete a verification. Attempts and expiry are enforced here,
    server-side, so the browser cannot extend or guess its way through.
    ``consumed_at`` marks a used or superseded code; a new request invalidates
    the previous one in the same transaction.
    """

    __tablename__ = "auth_verifications"
    __table_args__ = (
        Index("ix_auth_verification_user", "user_id", "consumed_at"),
        Index("ix_auth_verification_expiry", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    #: registration | login — what the code is proving.
    purpose: Mapped[str] = mapped_column(String(24), default="registration")
    #: telegram today; kept explicit so another channel can be added later.
    channel: Mapped[str] = mapped_column(String(16), default="telegram")
    #: The chat id the code was sent to (an address, never a secret).
    destination: Mapped[str] = mapped_column(String(64), default="")
    #: SHA-256 of the numeric code. The code itself is never stored.
    code_hash: Mapped[str] = mapped_column(String(64), index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )


class LiveEventRecord(Base):
    """One durable lifecycle event for the Live Trading Room.

    The row is written by the service that performed the transition — an engine
    scan, a risk decision, an order submission, a fill, a position change — not by
    the browser asking for an update. ``id`` is the stream cursor: it is global,
    monotonic and shared by every process, so a reconnecting client asks for
    ``id > cursor`` and receives exactly the events it missed.

    ``detail`` is scrubbed JSON. Credentials, tokens and secrets never reach it:
    the payload is cleaned before the insert, not on read.
    """

    __tablename__ = "live_trading_events"
    __table_args__ = (
        Index("ix_live_event_account_id", "account_id", "id"),
        Index("ix_live_event_engine_id", "engine_id", "id"),
        Index("ix_live_event_type_id", "event_type", "id"),
        Index("ix_live_event_symbol_id", "symbol", "id"),
        Index("ix_live_event_occurred", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, index=True
    )
    account_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    engine_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    symbol: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    timeframe: Mapped[str | None] = mapped_column(String(8), nullable=True)
    event_type: Mapped[str] = mapped_column(String(40), index=True)
    severity: Mapped[str] = mapped_column(String(12), default="info", index=True)
    source: Mapped[str] = mapped_column(String(32), default="engine")
    message: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    signal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    plan_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    position_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )


class NotificationEvent(Base):
    """One monitoring event, recorded whether or not it was delivered.

    Until this table existed a notification was a log line: no history, no way to
    answer "what happened at 03:14", and nothing for a phone to fetch. The row is
    written *before* delivery is attempted, so an event that could not be
    delivered is still visible — which is the interesting case.

    ``fields`` holds scrubbed strings only: a payload that accidentally carried a
    token is redacted before it is stored, not after.
    """

    __tablename__ = "notification_events"
    __table_args__ = (
        Index("ix_notification_when", "occurred_at"),
        Index("ix_notification_event", "event", "occurred_at"),
        Index("ix_notification_account", "account_id", "occurred_at"),
        Index("ix_notification_severity", "severity", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, index=True
    )
    #: The stable event name (see ``app/observability/notifications.EVENTS``).
    event: Mapped[str] = mapped_column(String(48), index=True)
    #: info | warning | error | critical
    severity: Mapped[str] = mapped_column(String(12), default="info", index=True)
    #: engine | broker | risk | execution | market_data | auth | system
    category: Mapped[str] = mapped_column(String(16), default="system", index=True)
    message: Mapped[str] = mapped_column(Text, default="")
    fields: Mapped[dict] = mapped_column(JSON, default=dict)
    account_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    engine_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    environment: Mapped[str] = mapped_column(String(8), default="")
    #: pending | delivered | failed | suppressed | skipped (no channel configured)
    delivery_status: Mapped[str] = mapped_column(
        String(12), default="pending", index=True
    )
    delivery_channel: Mapped[str] = mapped_column(String(16), default="")
    delivery_attempts: Mapped[int] = mapped_column(Integer, default=0)
    delivery_error: Mapped[str] = mapped_column(String(200), default="")
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The engine or account that emitted it, when that is not the account itself.
    source: Mapped[str] = mapped_column(String(32), default="server")


# ---------------------------------------------------------------------------
# Operational incidents and recovery actions
#
# Incidents are derived from durable facts (alerts, execution events, engine
# state, feed status), but they become first-class rows here: a resolved
# incident survives the pruning of the notification that first raised it, and an
# acknowledgement is a record with an actor and a timestamp rather than a flag.
# ---------------------------------------------------------------------------


class IncidentRecord(Base):
    """One persisted operational incident.

    ``id`` is the stable derived identity (``notification:<id>``,
    ``execution:<id>``, ``engine:<id>``, ``calendar:<name>``). Re-deriving the
    same fact updates this row instead of creating a second one, so an incident
    has one history and one acknowledgement state.
    """

    __tablename__ = "incidents"
    __table_args__ = (
        Index("ix_incident_status", "status", "severity"),
        Index("ix_incident_occurred", "last_occurrence"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    #: MARKET_DATA_FAILURE | BROKER_DISCONNECTION | EXECUTION_FAILURE | ...
    category: Mapped[str] = mapped_column(String(48), index=True)
    #: INFO | LOW | MEDIUM | HIGH | CRITICAL
    severity: Mapped[str] = mapped_column(String(12), index=True, default="MEDIUM")
    component: Mapped[str] = mapped_column(String(96), default="")
    engine_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    account_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    #: DETECTED | INVESTIGATING | CONTAINED | RECOVERY_PENDING | RECOVERING |
    #: RESOLVED | FAILED
    status: Mapped[str] = mapped_column(String(24), default="DETECTED", index=True)
    recovery_status: Mapped[str] = mapped_column(String(24), default="PENDING")
    description: Mapped[str] = mapped_column(Text, default="")
    detection_source: Mapped[str] = mapped_column(String(120), default="")
    suspected_cause: Mapped[str] = mapped_column(String(240), default="")
    #: ``None`` until an operator establishes one; never inferred.
    root_cause: Mapped[str | None] = mapped_column(String(240), nullable=True)
    first_occurrence: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_occurrence: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    evidence_reference: Mapped[str] = mapped_column(String(160), default="")
    related_cycles: Mapped[list] = mapped_column(JSON, default=list)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class RecoveryActionRecord(Base):
    """Append-only record of one acknowledgement or recovery request.

    ``changes_trading_state`` is written explicitly so an audit reader can tell a
    request to resume automation from an actual change. This application never
    writes ``True`` from this table's endpoints.
    """

    __tablename__ = "recovery_actions"
    __table_args__ = (
        Index("ix_recovery_action_incident", "incident_id", "created_at"),
        Index("ix_recovery_action_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[str | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: acknowledge | health_recheck | request_resume
    action: Mapped[str] = mapped_column(String(32), index=True)
    actor: Mapped[str] = mapped_column(String(64), default="operator")
    #: investigated | contained | resolved | requested | recorded
    result: Mapped[str] = mapped_column(String(24), default="recorded")
    note: Mapped[str] = mapped_column(Text, default="")
    changes_trading_state: Mapped[bool] = mapped_column(Boolean, default=False)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, index=True
    )


class AgentRunRecord(Base):
    """One intelligence-agent execution, durable across restarts.

    The first-class columns are the ones the desk filters and counts by. ``payload``
    holds the complete validated :class:`~app.agents.contracts.AgentRun`, so evidence,
    observations and structured output survive with the run and are revalidated when
    read back rather than being trusted as loosely-typed JSON.
    """

    __tablename__ = "agent_runs"
    __table_args__ = (
        Index("ix_agent_run_cycle", "cycle_id", "started_at"),
        Index("ix_agent_run_agent_started", "agent", "started_at"),
        Index("ix_agent_run_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    agent: Mapped[str] = mapped_column(String(16), index=True)
    cycle_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    code: Mapped[str] = mapped_column(String(64), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str] = mapped_column(Text, default="")
    timed_out: Mapped[bool] = mapped_column(Boolean, default=False)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    deterministic: Mapped[bool] = mapped_column(Boolean, default=True)
    #: The full ``AgentRun.to_dict()``; revalidated through the contract on read.
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, index=True
    )


class AuditChainRecord(Base):
    """One link in a hash-linked audit stream.

    ``seq`` is per stream and unique with ``stream``. ``payload`` is the exact
    canonical body used to compute ``record_sha256``, so verification is a pure
    recomputation and does not depend on another table.
    """

    __tablename__ = "audit_chain"
    __table_args__ = (
        UniqueConstraint("stream", "seq", name="uq_audit_chain_stream_seq"),
        Index("ix_audit_chain_stream_seq", "stream", "seq"),
        Index("ix_audit_chain_recorded", "recorded_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stream: Mapped[str] = mapped_column(String(32), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    prev_sha256: Mapped[str] = mapped_column(String(64))
    record_sha256: Mapped[str] = mapped_column(String(64), index=True)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, index=True
    )
