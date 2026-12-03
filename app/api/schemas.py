"""API request schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SyncRequest(BaseModel):
    symbol: str = "EURUSD"
    timeframe: str = "H1"
    limit: int = Field(default=300, ge=50, le=5000)


class ScanRequest(BaseModel):
    timeframe: str = "H1"
    symbols: list[str] | None = None
    limit: int = Field(default=400, ge=260, le=5000)


class BacktestRequest(BaseModel):
    strategy: str | None = None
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


# AutotraderReleaseRequest removed: confirmation is handled manually in the route

