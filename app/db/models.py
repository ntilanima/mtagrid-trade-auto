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

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    starting_balance: Mapped[float] = mapped_column(Float)
    balance: Mapped[float] = mapped_column(Float)
    label: Mapped[str] = mapped_column(String(16), default="PAPER")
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
    scope: Mapped[str] = mapped_column(String(32), index=True)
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
