"""The strategy registry.

Until now there was one strategy class and a factory wired to it, so "assign a
strategy to an engine" meant "assign the only strategy". A registry makes the
sentence true: every strategy declares an id, a version, the parameters it accepts
(with bounds), what it needs to run, and a constructor.

Three rules, for the same reason the rest of this project has them:

1. **Unknown keys are refused, not defaulted.** A typo in ``strategy_key`` is a
   configuration error, not a silent fall back to the default strategy.
2. **Parameters are validated before construction.** The console can offer the
   bounds because they are declared here, not inferred from a docstring.
3. **A version is part of the identity.** A signal records which version produced
   it, so a later change to the logic does not rewrite history.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.strategies.base import Strategy

__all__ = [
    "PARAMETER_KINDS",
    "ParameterSpec",
    "StrategyError",
    "StrategyRegistry",
    "StrategySpec",
    "registry",
]


class StrategyError(RuntimeError, ValueError):
    """A strategy cannot be resolved or built. ``code`` is stable for clients.

    It is also a ``ValueError`` on purpose: callers (and older tests) that treated
    a bad strategy name as a bad request keep working, while new code can branch on
    the stable ``code``.
    """

    def __init__(self, message: str, *, code: str = "STRATEGY_ERROR") -> None:
        super().__init__(message)
        self.code = code


class ParameterNotFound(StrategyError):
    code = "PARAMETER_UNKNOWN"


#: Kinds the console knows how to render.  Deliberately small.
PARAMETER_KINDS = ("int", "float", "bool", "symbol_list", "timeframe_list")


@dataclass(frozen=True)
class ParameterSpec:
    """One tunable value, with the bounds the console needs to offer it."""

    name: str
    kind: str
    default: Any
    label: str = ""
    help_text: str = ""
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None

    def __post_init__(self) -> None:
        if self.kind not in PARAMETER_KINDS:
            raise StrategyError(
                f"parameter {self.name} has an unsupported kind {self.kind!r}",
                code="PARAMETER_KIND_INVALID",
            )

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "default": self.default,
            "label": self.label or self.name.replace("_", " ").title(),
            "help": self.help_text,
            "min": self.minimum,
            "max": self.maximum,
            "step": self.step,
        }

    def coerce(self, value: Any) -> Any:
        """Convert and bound-check one value.  A bad value is a refusal."""

        if self.kind == "bool":
            if isinstance(value, bool):
                return value
            text = str(value).strip().lower()
            if text in ("1", "true", "yes", "on"):
                return True
            if text in ("0", "false", "no", "off"):
                return False
            raise StrategyError(
                f"{self.name} must be a boolean", code="PARAMETER_INVALID"
            )
        if self.kind == "int":
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise StrategyError(
                    f"{self.name} must be an integer", code="PARAMETER_INVALID"
                ) from exc
            self._check_bounds(number)
            return number
        if self.kind == "float":
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise StrategyError(
                    f"{self.name} must be a number", code="PARAMETER_INVALID"
                ) from exc
            self._check_bounds(number)
            return number
        # Lists of symbols or timeframes.
        if isinstance(value, str):
            items = [item.strip() for item in value.split(",") if item.strip()]
        elif isinstance(value, (list, tuple)):
            items = [str(item).strip() for item in value if str(item).strip()]
        else:
            raise StrategyError(
                f"{self.name} must be a list or a comma-separated string",
                code="PARAMETER_INVALID",
            )
        return [item.upper() for item in items]

    def _check_bounds(self, number: float) -> None:
        if self.minimum is not None and number < self.minimum:
            raise StrategyError(
                f"{self.name} must be at least {self.minimum}",
                code="PARAMETER_OUT_OF_RANGE",
            )
        if self.maximum is not None and number > self.maximum:
            raise StrategyError(
                f"{self.name} must be at most {self.maximum}",
                code="PARAMETER_OUT_OF_RANGE",
            )


@dataclass(frozen=True)
class StrategySpec:
    """Everything the platform needs to know about one strategy, without a wire."""

    key: str
    name: str
    version: str
    description: str
    factory: Callable[..., Strategy]
    parameters: tuple[ParameterSpec, ...] = field(default_factory=tuple)
    supported_timeframes: tuple[str, ...] = ("M5", "M15", "M30", "H1", "H4", "D1")
    min_history: int = 250
    required_data: tuple[str, ...] = ("close", "high", "low")
    tags: tuple[str, ...] = ()
    # --- strategy-intelligence metadata (all optional, backwards compatible) ---
    #: trend | momentum | mean_reversion | breakout | hybrid
    category: str = ""
    #: Supported instruments; empty means every modelled instrument.
    supported_instruments: tuple[str, ...] = ()
    #: Indicators the rules read (documentation + regime suitability).
    required_indicators: tuple[str, ...] = ()
    #: Human-readable rule pieces, so a decision can cite its conditions.
    entry_conditions: tuple[str, ...] = ()
    exit_conditions: tuple[str, ...] = ()
    stop_logic: str = ""
    take_profit_logic: str = ""
    invalidations: tuple[str, ...] = ()
    #: Market regimes (see app.strategy_intelligence.regime) this suits. Empty = any.
    suitable_regimes: tuple[str, ...] = ()
    #: Operational status: enabled | disabled | experimental.
    status: str = "enabled"

    def __post_init__(self) -> None:
        if not self.key or self.key != self.key.strip().lower():
            raise StrategyError(
                f"strategy key {self.key!r} must be lower-case and non-empty",
                code="STRATEGY_KEY_INVALID",
            )
        if not self.version:
            raise StrategyError(
                f"strategy {self.key} has no version", code="STRATEGY_VERSION_REQUIRED"
            )
        seen: set[str] = set()
        for parameter in self.parameters:
            if parameter.name in seen:
                raise StrategyError(
                    f"strategy {self.key} declares {parameter.name} twice",
                    code="PARAMETER_DUPLICATE",
                )
            seen.add(parameter.name)

    @property
    def parameter_map(self) -> dict[str, ParameterSpec]:
        return {parameter.name: parameter for parameter in self.parameters}

    def defaults(self) -> dict[str, Any]:
        return {parameter.name: parameter.default for parameter in self.parameters}

    def validate(self, values: Mapping[str, Any] | None) -> dict[str, Any]:
        """Return a complete, bounded parameter set.

        An unknown name is refused rather than ignored: a silently dropped
        parameter looks exactly like a strategy that ignores its settings.
        """

        supplied = dict(values or {})
        known = self.parameter_map
        unknown = sorted(set(supplied) - set(known))
        if unknown:
            raise StrategyError(
                f"unknown parameters for {self.key}: {', '.join(unknown)}",
                code="PARAMETER_UNKNOWN",
            )
        resolved: dict[str, Any] = {}
        for name, parameter in known.items():
            resolved[name] = parameter.coerce(supplied.get(name, parameter.default))
        return resolved

    def build(self, values: Mapping[str, Any] | None = None) -> Strategy:
        resolved = self.validate(values)
        try:
            return self.factory(**resolved)
        except StrategyError:
            raise
        except Exception as exc:  # noqa: BLE001 - a bad config is a refusal
            raise StrategyError(
                f"{self.key} refused its parameters: {exc}",
                code="STRATEGY_PARAMETERS_REJECTED",
            ) from exc

    def describe(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "category": self.category,
            "supported_instruments": list(self.supported_instruments),
            "supported_timeframes": list(self.supported_timeframes),
            "min_history": self.min_history,
            "required_data": list(self.required_data),
            "required_indicators": list(self.required_indicators),
            "entry_conditions": list(self.entry_conditions),
            "exit_conditions": list(self.exit_conditions),
            "stop_logic": self.stop_logic,
            "take_profit_logic": self.take_profit_logic,
            "invalidations": list(self.invalidations),
            "suitable_regimes": list(self.suitable_regimes),
            "status": self.status,
            "tags": list(self.tags),
            "parameters": [parameter.describe() for parameter in self.parameters],
            "defaults": self.defaults(),
        }


class StrategyRegistry:
    """An explicit, ordered registry.  No entry-point magic, no import scanning."""

    def __init__(self) -> None:
        self._specs: dict[str, StrategySpec] = {}

    def register(self, spec: StrategySpec) -> StrategySpec:
        if spec.key in self._specs:
            raise StrategyError(
                f"strategy {spec.key} is already registered", code="STRATEGY_DUPLICATE"
            )
        self._specs[spec.key] = spec
        return spec

    def keys(self) -> list[str]:
        return list(self._specs)

    def specs(self) -> list[StrategySpec]:
        return list(self._specs.values())

    def has(self, key: str) -> bool:
        return (key or "").strip().lower() in self._specs

    def get(self, key: str) -> StrategySpec:
        resolved = (key or "").strip().lower()
        spec = self._specs.get(resolved)
        if spec is None:
            raise StrategyError(
                f"no strategy is registered as {key!r}; known: "
                + ", ".join(sorted(self._specs)),
                code="STRATEGY_NOT_FOUND",
            )
        return spec

    def describe_all(self) -> list[dict[str, Any]]:
        return [spec.describe() for spec in self._specs.values()]

    def clear(self) -> None:
        """Tests only: drop every registration so a module can re-register."""

        self._specs.clear()


#: The process-wide registry.  Populated by ``app.strategies.builtins``.
registry = StrategyRegistry()

