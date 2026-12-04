"""Build a strategy from persisted configuration, through the registry.

Strategy parameters are stored settings, not source constants, so the paper
engine and the analysis endpoints construct strategies here. Backtests that sweep
parameters pass an explicit mapping instead.

An unknown ``strategy_key`` is a refusal (``STRATEGY_NOT_FOUND``), not a quiet
fallback to the default: a typo in a configuration must be visible.
"""

from __future__ import annotations

from typing import Any, Mapping

from app.strategies.base import Strategy
from app.strategies.builtins import register_builtins
from app.strategies.registry import registry


def build_strategy(
    config: Any | None = None,
    *,
    key: str | None = None,
    values: Mapping[str, Any] | None = None,
) -> Strategy:
    """Return a strategy honouring the configured parameters.

    ``config`` keeps the historical signature working: it can be a dataclass (as
    a sweep passes), a mapping of parameter values, or ``None`` to read the
    runtime document.
    """

    register_builtins()
    resolved_key = key
    resolved_values: dict[str, Any] = dict(values or {})

    if config is not None:
        if isinstance(config, Mapping):
            resolved_values = {**dict(config), **resolved_values}
        else:
            # A dataclass instance from a parameter sweep.
            for field in getattr(type(config), "__dataclass_fields__", {}):
                resolved_values.setdefault(field, getattr(config, field))

    if resolved_key is None or not resolved_values:
        try:
            from app.runtime_config.service import runtime

            document = runtime.strategy_config()
            document_values = (
                document.to_dict() if hasattr(document, "to_dict") else dict(document)
            )
            resolved_values = {**document_values, **resolved_values}
            resolved_key = resolved_key or getattr(document, "strategy_key", None)
        except Exception:  # pragma: no cover - a settings outage must not stop paper trading
            pass

    spec = registry.get(resolved_key or _default_key())
    # Only parameters this strategy declares are passed; the runtime document may
    # carry fields that belong to a different strategy.
    for field in spec.parameter_map:
        resolved_values.setdefault(field, spec.defaults()[field])
    filtered = {name: value for name, value in resolved_values.items() if name in spec.parameter_map}
    return spec.build(filtered)


def _default_key() -> str:
    from app.strategies import DEFAULT_STRATEGY

    return DEFAULT_STRATEGY
