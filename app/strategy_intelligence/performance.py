"""Per-strategy performance monitoring.

Computed from what the platform actually persisted — signal history and the
execution ledger. Every figure that cannot be measured is ``None`` with a note,
never a guess. **Advisory only**: nothing here promotes or disables a strategy
automatically, so a small recent sample never rewrites the pool.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

__all__ = ["StrategyPerformanceService"]


def _new_stats() -> dict[str, Any]:
    return {
        "signals": 0, "by_instrument": {}, "by_timeframe": {},
        "executions_attempted": 0, "fills": 0, "rejected": 0,
        "realised_pnl_known": 0, "realised_pnl": 0.0, "wins": 0, "losses": 0,
        "gross_profit": 0.0, "gross_loss": 0.0,
        "reward_risk_sum": 0.0, "reward_risk_n": 0, "recent_signals": 0,
    }


class StrategyPerformanceService:
    """Summarise each registered strategy's recorded activity."""

    def __init__(self, *, session_factory: Any | None = None, recent: int = 50) -> None:
        self._session_factory = session_factory
        self._recent = max(1, int(recent))

    def _session(self):
        if self._session_factory is not None:
            return self._session_factory()
        from app.db.database import SessionLocal

        return SessionLocal()

    def summary(self, *, limit: int = 5000) -> dict[str, Any]:
        from app.strategies import register_builtins
        from app.strategies.registry import registry

        register_builtins()
        keys = registry.keys()
        stats = {key: _new_stats() for key in keys}
        notes: list[str] = []
        recent_by_key: dict[str, int] = {key: 0 for key in keys}

        try:
            from app.db.models import ExecutionRecord, SignalRecord

            with self._session() as session:
                signals = list(
                    session.execute(
                        select(SignalRecord).order_by(SignalRecord.id.desc()).limit(limit)
                    ).scalars()
                )
                executions = list(
                    session.execute(
                        select(ExecutionRecord).order_by(ExecutionRecord.id.desc()).limit(limit)
                    ).scalars()
                )
        except Exception as exc:  # noqa: BLE001 - a missing table is a state
            notes.append(f"performance history unavailable: {type(exc).__name__}")
            signals, executions = [], []

        for row in signals:
            bucket = stats.setdefault(row.strategy, _new_stats())
            bucket["signals"] += 1
            bucket["by_instrument"][row.symbol] = bucket["by_instrument"].get(row.symbol, 0) + 1
            bucket["by_timeframe"][row.timeframe] = bucket["by_timeframe"].get(row.timeframe, 0) + 1
            try:
                bucket["reward_risk_sum"] += float(row.reward_risk or 0.0)
                bucket["reward_risk_n"] += 1
            except (TypeError, ValueError):
                pass
            if recent_by_key.get(row.strategy, 0) < self._recent:
                recent_by_key[row.strategy] = recent_by_key.get(row.strategy, 0) + 1
                bucket["recent_signals"] += 1

        for row in executions:
            request = row.request if isinstance(row.request, dict) else {}
            key = str(request.get("strategy") or "")
            if not key:
                continue
            bucket = stats.setdefault(key, _new_stats())
            bucket["executions_attempted"] += 1
            status = str(row.status or "").lower()
            if status in ("filled", "placed", "submitted"):
                bucket["fills"] += 1
            elif status in ("rejected", "cancelled"):
                bucket["rejected"] += 1
            if row.profit is not None:
                profit = float(row.profit)
                bucket["realised_pnl_known"] += 1
                bucket["realised_pnl"] += profit
                if profit > 0:
                    bucket["wins"] += 1
                    bucket["gross_profit"] += profit
                elif profit < 0:
                    bucket["losses"] += 1
                    bucket["gross_loss"] += abs(profit)

        return self._render(registry, keys, stats, notes, signals, executions)

    def _render(self, registry, keys, stats, notes, signals, executions) -> dict[str, Any]:
        strategies: list[dict[str, Any]] = []
        for key in keys:
            spec = registry.get(key)
            bucket = stats.get(key, _new_stats())
            known = bucket["realised_pnl_known"]
            win_rate = (bucket["wins"] / known) if known else None
            profit_factor = (
                round(bucket["gross_profit"] / bucket["gross_loss"], 3)
                if bucket["gross_loss"] > 0
                else None
            )
            avg_rr = (
                bucket["reward_risk_sum"] / bucket["reward_risk_n"]
                if bucket["reward_risk_n"]
                else None
            )
            strategies.append(
                {
                    "key": key,
                    "name": spec.name,
                    "version": spec.version,
                    "category": spec.category,
                    "status": spec.status,
                    "suitable_regimes": list(spec.suitable_regimes),
                    "signals": bucket["signals"],
                    "recent_signals": bucket["recent_signals"],
                    "by_instrument": dict(bucket["by_instrument"]),
                    "by_timeframe": dict(bucket["by_timeframe"]),
                    "executions_attempted": bucket["executions_attempted"],
                    "fills": bucket["fills"],
                    "rejected": bucket["rejected"],
                    "realised_pnl_known": known,
                    "realised_pnl": round(bucket["realised_pnl"], 2) if known else None,
                    "wins": bucket["wins"] if known else None,
                    "losses": bucket["losses"] if known else None,
                    "win_rate": None if win_rate is None else round(win_rate, 3),
                    "profit_factor": profit_factor,
                    "avg_reward_risk": None if avg_rr is None else round(avg_rr, 3),
                    "max_drawdown": None,
                    "max_drawdown_note": (
                        "needs per-strategy equity attribution (not yet persisted)"
                    ),
                }
            )

        notes.append(
            "Advisory only: figures come from recorded signals and the execution "
            "ledger. Unknown values are None, never inferred. Nothing here promotes "
            "or disables a strategy automatically."
        )
        if not signals and not executions:
            notes.append("No signals or executions recorded yet.")
        return {"strategies": strategies, "notes": notes}

