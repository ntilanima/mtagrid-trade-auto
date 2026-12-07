"""API request schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class SyncRequest(BaseModel):
    symbol: str = "EURUSD"
    timeframe: str = "H1"
    limit: int = Field(default=300, ge=50, le=5000)


class ScanRequest(BaseModel):
    timeframe: str = "H1"
    symbols: list[str] | None = None
    limit: int = Field(default=400, ge=260, le=5000)
    #: Read bars through one account's own broker session instead of the shared
    #: stored series. The scan opens that session for data only and places nothing.
    account_id: str | None = None


class BacktestRequest(BaseModel):
    strategy: str | None = None
    #: Which bars to simulate on. ``account_id`` names a registered account and reads that
    #: account's **own** broker feed (which is what "MT5" or "cTrader" means as a source);
    #: ``source`` covers the shared series and the labelled simulation:
    #: ``deployment`` follows the configured provider (the old behaviour), ``broker`` refuses
    #: rather than substitute when only synthetic bars exist, and ``synthetic`` generates its
    #: own series so the run is reproducible without a feed. ``account_id`` wins when both are
    #: supplied.
    account_id: str | None = Field(default=None, max_length=64)
    source: Literal["deployment", "broker", "synthetic"] | None = None
    symbol: str = "EURUSD"
    timeframe: str = "H1"
    limit: int = Field(default=2000, ge=300, le=20000)
    starting_balance: float | None = Field(default=None, gt=0)
    spread_pips: float | None = Field(default=None, ge=0, le=20)
    commission_per_lot: float | None = Field(default=None, ge=0, le=100)


class SweepRequest(BaseModel):
    strategy: str | None = None
    symbol: str = "EURUSD"
    timeframe: str = "H1"
    limit: int = Field(default=4000, ge=500, le=20000)
    starting_balance: float | None = Field(default=None, gt=0)
    spread_pips: float | None = Field(default=None, ge=0, le=20)
    commission_per_lot: float | None = Field(default=None, ge=0, le=100)
    parameters: dict[str, list[float]] | None = None
    max_combinations: int = Field(default=60, ge=1, le=200)
    min_trades: int = Field(default=3, ge=0, le=1000)


class WalkForwardRequest(SweepRequest):
    train_bars: int = Field(default=1200, ge=350, le=20000)
    test_bars: int = Field(default=400, ge=50, le=10000)
    step_bars: int | None = Field(default=None, ge=20, le=10000)


class PaperTickRequest(BaseModel):
    symbol: str = "EURUSD"
    timeframe: str = "H1"
    limit: int = Field(default=400, ge=260, le=5000)


class ExplainRequest(BaseModel):
    symbol: str = "EURUSD"
    timeframe: str = "H1"
    limit: int = Field(default=400, ge=260, le=2000)


class AutotraderHaltRequest(BaseModel):
    reason: str = Field(default="operator", max_length=120)


class AutotraderProtectRequest(BaseModel):
    """Protective management only: it can tighten a stop or reduce size."""

    broker: str | None = None
    break_even_at_r: float = Field(default=1.0, gt=0, le=10)
    trail_at_r: float = Field(default=1.5, gt=0, le=10)
    trail_distance_r: float = Field(default=0.5, gt=0, le=5)
    partial_at_r: float = Field(default=1.0, gt=0, le=10)
    partial_fraction: float = Field(default=0.5, gt=0, lt=1)
    max_holding_hours: float = Field(default=48.0, gt=0, le=720)

    def rules(self) -> dict:
        return self.model_dump(exclude={"broker"})


class AutotraderReconcileRequest(BaseModel):
    broker: str | None = None


class AutotraderConnectRequest(BaseModel):
    """Which registered account a broker session belongs to.

    It names an account, never a trade: no side, no price and no volume.  Every
    account must be registered (CONSTITUTION Article 2.6), so a deployment
    cannot open a session for an account id that only exists in ``.env``.
    ``account_id`` is required only when the registry holds more than one
    eligible account for a routed broker — the console never guesses which
    funded account to use.
    """

    account_id: str | None = Field(default=None, max_length=64)


class AutotraderCycleRequest(BaseModel):
    """One strategy cycle: evaluate the newest closed bar and submit at most one
    signal.  It carries no side, price or volume: those come from the strategy
    and the risk gate, never from a request body.

    ``broker`` selects *which connected adapter* the cycle targets — the operator's
    choice of scope, not an instruction about the trade. Without it the cycle needs
    exactly one connected broker, which made the console's Cycle button refuse with
    ``BROKER_REQUIRED`` as soon as two were connected.
    """

    broker: str | None = Field(default=None, max_length=16)
    symbol: str | None = Field(default=None, max_length=16)
    timeframe: str | None = Field(default=None, max_length=8)
    limit: int | None = Field(default=None, ge=260, le=5000)


class AutotraderTicketRequest(BaseModel):
    """A deliberate demo market order.

    The operator chooses direction and stop distance only: size comes from the
    risk gate against the broker's equity, and the price comes from the broker's
    own quote.  ``confirmation`` must repeat the documented word.
    """

    symbol: str = Field(..., max_length=16)
    side: Literal["BUY", "SELL"]
    stop_pips: float = Field(..., gt=0, le=500)
    reward_risk: float | None = Field(default=None, ge=1, le=10)
    confirmation: str = Field(..., max_length=16)


class AutotraderCloseRequest(BaseModel):
    position_id: str = Field(..., max_length=32)
    broker: str | None = Field(default=None, max_length=16)
    confirmation: str = Field(..., max_length=16)


# AutotraderReleaseRequest removed: confirmation is handled manually in the route

