"""Strategy catalogue: what exists, what it accepts, and what it needs.

Read-only. Assigning a strategy is a configuration change
(``PATCH /api/accounts/{id}`` with ``strategy_key``), not a route here — and no
route in this module can start, stop or execute anything.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.strategies.registry import StrategyError, registry

router = APIRouter(prefix="/api/strategies", tags=["strategies"])


@router.get("")
def list_strategies() -> dict:
    """Every registered strategy with its parameters and bounds."""

    specs = registry.describe_all()
    return {
        "strategies": specs,
        "count": len(specs),
        "default": specs[0]["key"] if specs else None,
    }


@router.get("/{key}")
def describe_strategy(
    key: str,
    symbol: str | None = Query(default=None, description="check symbol support"),
    timeframe: str | None = Query(default=None, description="check timeframe support"),
) -> dict:
    """One strategy, optionally checked against a symbol and timeframe."""

    try:
        spec = registry.get(key)
    except StrategyError as exc:
        raise HTTPException(
            status_code=404, detail={"code": exc.code, "message": str(exc)}
        ) from exc

    payload = spec.describe()
    checks: dict[str, object] = {}
    if timeframe:
        wanted = timeframe.strip().upper()
        checks["timeframe_supported"] = wanted in spec.supported_timeframes
        checks["timeframe"] = wanted
    if symbol:
        # Symbol support is a broker question, not a strategy one: the strategy
        # works on any instrument that publishes OHLC. Say so rather than imply a
        # whitelist it does not have.
        checks["symbol"] = symbol.strip().upper()
        checks["symbol_note"] = (
            "this strategy accepts any instrument that publishes OHLC bars; "
            "availability is decided by the broker's symbol table"
        )
    payload["checks"] = checks
    return payload
