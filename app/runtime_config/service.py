"""Resolve, validate and apply runtime settings.

Precedence is deliberately narrow: the deployment (``.env``) is the ceiling and a
runtime value may only move inside it. Nothing here can enable live trading,
arm the execution layer, change a credential or turn on dual execution — those
keys do not exist in the schema.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError

from app.config import Settings, settings
from app.runtime_config.schema import (
    SECTION_LABELS,
    SECTION_MODELS,
    RuntimeSettings,
    SessionSettings,
    StrategySettings,
)
from app.runtime_config.store import SettingsStore

__all__ = [
    "RuntimeConfig",
    "SettingsValidationError",
    "runtime",
    "session_allows",
]

logger = logging.getLogger(__name__)


def _announce(event: str, message: str, **fields: Any) -> None:
    """Tell the operator/admin channel about a change. Never fails the change.

    Observability is a courtesy, not a control: a settings write that succeeded
    must not be reported as failed because Telegram was unreachable, and a
    notification must never be able to alter what was written.
    """

    try:
        from app.observability.notifications import notify_async

        notify_async(event, message, **fields)
    except Exception:  # pragma: no cover - the write already happened
        logger.debug("settings change could not be announced", exc_info=False)


#: Fixed UTC windows per session. Documented in the settings UI.
SESSION_WINDOWS: dict[str, tuple[int, int]] = {
    "sydney": (21, 6),
    "tokyo": (0, 9),
    "london": (7, 16),
    "new_york": (12, 21),
}


class SettingsValidationError(ValueError):
    """A requested change is invalid, unsafe or incompatible.

    ``errors`` is a list of ``{"field", "message"}`` rows the console renders
    next to the offending input.
    """

    code = "SETTINGS_INVALID"

    def __init__(self, errors: list[dict[str, str]], *, code: str | None = None) -> None:
        self.errors = errors
        if code:
            self.code = code
        message = "; ".join(f"{row['field']}: {row['message']}" for row in errors) or "invalid settings"
        super().__init__(message)


def _in_window(hour: int, start: int, end: int) -> bool:
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def session_allows(policy: SessionSettings, now: datetime | None = None) -> tuple[bool, str]:
    """Whether the session filter permits an entry now (UTC).

    Returns ``(allowed, reason)``. When enforcement is off the answer is always
    ``True`` so the shipped behaviour is unchanged.
    """

    if not policy.enforce:
        return True, "session filter disabled"
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    weekday = moment.weekday()
    if policy.block_weekend and weekday >= 5:
        return False, "weekend"
    if weekday not in policy.trading_days:
        return False, f"weekday {weekday} not in the allowed trading days"

    minutes = moment.hour * 60 + moment.minute
    start_h, start_m = (int(part) for part in policy.window_start_utc.split(":"))
    end_h, end_m = (int(part) for part in policy.window_end_utc.split(":"))
    start, end = start_h * 60 + start_m, end_h * 60 + end_m
    if start != end:
        inside = (start <= minutes < end) if start < end else (minutes >= start or minutes < end)
        if not inside:
            return False, f"outside {policy.window_start_utc}-{policy.window_end_utc} UTC"

    if policy.sessions:
        if not any(_in_window(moment.hour, *SESSION_WINDOWS[name]) for name in policy.sessions):
            return False, "outside the enabled session windows"
    return True, "within session"


class RuntimeConfig:
    """Process-wide view of the persisted runtime document."""

    def __init__(self, store: SettingsStore | None = None, config: Settings | None = None) -> None:
        self.store = store or SettingsStore()
        self.config = config or settings
        self._lock = threading.RLock()
        self._doc = RuntimeSettings()
        self._booted = False
        self.pending_restart: set[str] = set()
        self.pending_reconnect: set[str] = set()
        self.load_error: str = ""
        #: Fields whose schema default is a placeholder, captured before anything can
        #: mutate the live ``Settings`` object. ``_apply`` writes runtime values back
        #: onto that object, so reading it later would report the last *applied*
        #: value as the deployment's, which is how a reset ends up on synthetic bars.
        self._deployment: dict[str, dict[str, Any]] = {
            "general": {
                "default_symbol": self.config.default_symbol,
                "default_timeframe": self.config.default_timeframe,
                "watchlist": self.config.symbol_list,
            },
            "market_data": {
                "provider": self.config.market_data_provider,
                "max_data_age_multiple": self.config.max_data_age_multiple,
            },
        }

    def deployment_baseline(self, section: str) -> dict[str, Any]:
        """The values a section follows when the deployment has no override."""

        return dict(self._deployment.get(section, {}))

    # --- lifecycle ----------------------------------------------------
    def load(self) -> RuntimeSettings:
        """Read the store, validate it and apply the dynamic fields."""

        with self._lock:
            raw = self.store.load()
            raw.pop("__meta__", None)
            # An unset section follows the deployment configuration.  The
            # schema defaults are placeholders, not a policy: without this a
            # deployment with MARKET_DATA_PROVIDER=ctrader would silently be
            # reset to the synthetic feed on every start.
            for section, values in self._deployment.items():
                stored = raw.setdefault(section, {})
                if isinstance(stored, dict):
                    for key, value in values.items():
                        stored.setdefault(key, value)
            document: dict[str, Any] = {}
            rejected: list[str] = []
            for section in SECTION_MODELS:
                values = raw.get(section)
                if values is None:
                    continue
                try:
                    document[section] = SECTION_MODELS[section].model_validate(values)
                except ValidationError as exc:
                    rejected.append(section)
                    logger.error(
                        "Stored settings for %s failed validation; defaults are used",
                        section,
                        extra={"event": "settings_load_rejected", "reason": section},
                    )
                    self.store.record(
                        setting=section,
                        old_value=values,
                        new_value=None,
                        actor="system",
                        source="startup",
                        validation="rejected",
                        detail=str(exc)[:200],
                    )
            self._doc = RuntimeSettings.model_validate(document)
            self.load_error = ", ".join(rejected)
            self._booted = True
            self._apply(self._doc)
            return self._doc

    def _ensure_loaded(self) -> None:
        if not self._booted:
            self.load()

    # --- reads --------------------------------------------------------
    def document(self) -> RuntimeSettings:
        self._ensure_loaded()
        return self._doc

    def risk(self):
        return self.document().risk

    def general(self):
        return self.document().general

    def market_data(self):
        return self.document().market_data

    def sessions(self) -> SessionSettings:
        return self.document().sessions

    def notifications(self):
        return self.document().notifications

    def execution(self):
        return self.document().restrictions

    def routing(self):
        return self.document().routing

    def strategy_settings(self) -> StrategySettings:
        return self.document().strategy

    def strategy_config(self):
        """The trend strategy's config object (kept for callers that expect one).

        Prefer :meth:`strategy_values` when the strategy is not known ahead of time:
        the section now carries every registered strategy's parameters.
        """

        from app.strategies import EmaTrendConfig

        return EmaTrendConfig(**self.strategy_settings().to_strategy_config())

    def strategy_values(self) -> dict:
        """Every strategy parameter set at this scope, filtered later by the spec."""

        return self.strategy_settings().values()

    def execution_paused(self) -> bool:
        return bool(self.document().restrictions.paused)

    def notifications_allowed(self, event: str) -> bool:
        """Whether the operator's policy delivers ``event``.

        ``deliver_all`` is the default, because a filter that silently drops the
        event an admin needed is worse than a busy phone: settings changes,
        credential writes, authorisation decisions and failures are exactly the
        traffic a narrow list used to lose. Turning it off restores the explicit
        selection below.
        """

        policy = self.document().notifications
        if not policy.enabled:
            return False
        return bool(policy.deliver_all or event in policy.events)

    def session_ok(self, now: datetime | None = None) -> tuple[bool, str]:
        return session_allows(self.sessions(), now)

    def snapshot(self) -> dict[str, Any]:
        """Values grouped by section (no metadata)."""

        doc = self.document()
        return {section: getattr(doc, section).model_dump() for section in SECTION_MODELS}

    # --- writes -------------------------------------------------------
    def update_section(
        self,
        section: str,
        patch: dict[str, Any],
        *,
        actor: str = "operator",
        source: str = "api",
    ) -> dict[str, Any]:
        """Merge, validate, persist, apply and audit one section."""

        if section not in SECTION_MODELS:
            raise SettingsValidationError(
                [{"field": section, "message": "unknown settings section"}],
                code="UNKNOWN_SECTION",
            )
        self._ensure_loaded()
        if not isinstance(patch, dict):  # pragma: no cover - guarded by the API
            raise SettingsValidationError([{"field": section, "message": "body must be an object"}])

        with self._lock:
            model = SECTION_MODELS[section]
            current = getattr(self._doc, section).model_dump()
            unknown = [key for key in patch if key not in model.model_fields]
            if unknown:
                raise SettingsValidationError(
                    [{"field": key, "message": "not a configurable setting"} for key in unknown],
                    code="UNKNOWN_SETTING",
                )
            merged = {**current, **patch}
            try:
                validated = model.model_validate(merged)
            except ValidationError as exc:
                raise SettingsValidationError(self._format_errors(section, exc)) from exc

            candidate = self._doc.model_copy(deep=True)
            setattr(candidate, section, validated)
            self._validate_cross(candidate, changed_section=section)

            old_values = getattr(self._doc, section).model_dump()
            new_values = validated.model_dump()
            changed = {
                key: value for key, value in new_values.items() if old_values.get(key) != value
            }
            if not changed:
                return self._section_payload(section, applied=True, changed={})

            version = self.store.save_section(section, new_values, actor=actor)
            candidate.version = version
            self.store.record(
                setting=section,
                old_value={key: old_values.get(key) for key in changed},
                new_value=changed,
                actor=actor,
                source=source,
                validation="ok",
                detail=f"version {version}",
            )
            self._doc = candidate
            self._apply(candidate, sections=(section,))
            _announce(
                "settings_changed",
                f"{section} settings changed by {actor} ({source}): "
                f"{', '.join(sorted(changed)) or 'no value differed'}",
                actor=actor,
                section=section,
                source=source,
                keys=",".join(sorted(changed))[:200],
                version=version,
            )
            return self._section_payload(section, applied=True, changed=changed)

    def reset_section(
        self, section: str, *, actor: str = "operator", source: str = "api"
    ) -> dict[str, Any]:
        if section not in SECTION_MODELS:
            raise SettingsValidationError(
                [{"field": section, "message": "unknown settings section"}],
                code="UNKNOWN_SECTION",
            )
        self._ensure_loaded()
        with self._lock:
            old_values = getattr(self._doc, section).model_dump()
            version = self.store.delete_section(section, actor=actor)
            candidate = self._doc.model_copy(deep=True)
            #: A reset removes the override; it does not impose the schema
            #: placeholder. Seeding the deployment's own values keeps a ctrader
            #: deployment on ctrader bars instead of silently switching the feed
            #: every account scope reads to generated data.
            seed = {**getattr(self._doc, section).model_dump(), **self.deployment_baseline(section)}
            reset_values = SECTION_MODELS[section].model_validate(
                {
                    name: (
                        seed[name]
                        if name in self._deployment.get(section, {})
                        else field.get_default(call_default_factory=True)
                    )
                    for name, field in SECTION_MODELS[section].model_fields.items()
                }
            )
            setattr(candidate, section, reset_values)
            candidate.version = version
            self.store.record(
                setting=section,
                old_value=old_values,
                new_value=reset_values.model_dump(),
                actor=actor,
                source=source,
                validation="ok",
                detail=f"reset to defaults (version {version})",
            )
            self._doc = candidate
            self._apply(candidate, sections=(section,))
            _announce(
                "settings_reset",
                f"{section} settings reset to defaults by {actor} ({source})",
                actor=actor,
                section=section,
                source=source,
                version=version,
            )
            return self._section_payload(section, applied=True, changed=old_values)

    # --- view ---------------------------------------------------------
    def effective_view(self) -> dict[str, Any]:
        """Everything the console needs to render the settings centre."""

        from app.runtime_config.schema import field_metadata

        doc = self.document()
        stored = self.store.load()
        sections: dict[str, Any] = {}
        for section, label in SECTION_LABELS.items():
            values = getattr(doc, section).model_dump()
            sections[section] = {
                "key": section,
                "label": label,
                "fields": [
                    {
                        **meta,
                        "value": values.get(meta["name"]),
                        "default": getattr(SECTION_MODELS[section](), meta["name"], None),
                        "overridden": section in stored,
                    }
                    for meta in field_metadata(section)
                ],
            }
        return {
            "version": doc.version,
            "sections": sections,
            "pending": {
                "restart": sorted(self.pending_restart),
                "reconnect": sorted(self.pending_reconnect),
            },
            "load_error": self.load_error,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

    def _section_payload(
        self, section: str, *, applied: bool, changed: dict[str, Any]
    ) -> dict[str, Any]:
        doc = self.document()
        return {
            "section": section,
            "values": getattr(doc, section).model_dump(),
            "version": doc.version,
            "changed": redact_keys(changed),
            "applied": applied,
            "requires_restart": sorted(self.pending_restart),
            "requires_reconnect": sorted(self.pending_reconnect),
        }

    # --- validation ---------------------------------------------------
    @staticmethod
    def _format_errors(section: str, exc: ValidationError) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error.get("loc", ()) if part != "body")
            rows.append(
                {
                    "field": f"{section}.{location}" if location else section,
                    "message": str(error.get("msg", "invalid value")),
                }
            )
        return rows

    def _validate_cross(self, document: RuntimeSettings, *, changed_section: str) -> None:
        """Rules that span sections, or that depend on the deployment ceiling."""

        errors: list[dict[str, str]] = []
        risk = document.risk
        strategy = document.strategy
        general = document.general
        market = document.market_data

        if risk.risk_per_trade_pct > risk.max_open_risk_pct + 1e-9:
            errors.append(
                {
                    "field": "risk.risk_per_trade_pct",
                    "message": "risk per trade cannot exceed the total open-risk limit",
                }
            )
        if not (risk.daily_loss_limit_pct <= risk.weekly_loss_limit_pct <= risk.monthly_loss_limit_pct):
            errors.append(
                {
                    "field": "risk.weekly_loss_limit_pct",
                    "message": "limits must increase: daily ≤ weekly ≤ monthly",
                }
            )
        if risk.min_reward_risk > strategy.reward_risk_target + 1e-9:
            errors.append(
                {
                    "field": "risk.min_reward_risk",
                    "message": "minimum R:R cannot exceed the strategy's reward target (every signal would be rejected)",
                }
            )
        if general.default_symbol not in general.watchlist:
            errors.append(
                {
                    "field": "general.default_symbol",
                    "message": "the default symbol must be part of the watchlist",
                }
            )
        if market.provider == "ctrader":
            allowed = bool(
                self.config.ctrader_api_approved
                and self.config.ctrader_credentials_present
                and self.config.ctrader_transport_enabled
            )
            if not allowed:
                errors.append(
                    {
                        "field": "market_data.provider",
                        "message": (
                            "ctrader requires approval, credentials and CTRADER_TRANSPORT_ENABLED "
                            "in the deployment; until then only synthetic data is available"
                        ),
                    }
                )
        if changed_section == "routing":
            mode = document.routing.mode
            if mode in ("ctrader_only", "hybrid_ctrader_primary") and not self.config.ctrader_execution_enabled:
                errors.append(
                    {
                        "field": "routing.mode",
                        "message": "cTrader execution is not authorised by this deployment (CTRADER_EXECUTION_ENABLED=false)",
                    }
                )

        if errors:
            raise SettingsValidationError(errors)

    # --- apply --------------------------------------------------------
    def _apply(self, document: RuntimeSettings, sections: tuple[str, ...] | None = None) -> None:
        """Push the dynamic values onto the live ``Settings`` object.

        Sections with restart/reconnect semantics are applied too (so a new
        engine or provider picks them up), but they are flagged so the operator
        knows the *running* component still uses the old value.
        """

        targets = sections or tuple(SECTION_MODELS)
        cfg = self.config
        try:
            if "general" in targets:
                cfg.default_symbol = document.general.default_symbol
                cfg.default_timeframe = document.general.default_timeframe
                cfg.symbols = ",".join(document.general.watchlist)
            if "risk" in targets:
                risk = document.risk
                cfg.risk_per_trade_pct = risk.risk_per_trade_pct
                cfg.daily_loss_limit_pct = risk.daily_loss_limit_pct
                cfg.weekly_loss_limit_pct = risk.weekly_loss_limit_pct
                cfg.monthly_loss_limit_pct = risk.monthly_loss_limit_pct
                cfg.max_drawdown_pct = risk.max_drawdown_pct
                cfg.max_consecutive_losses = risk.max_consecutive_losses
                cfg.max_daily_trades = risk.max_daily_trades
                cfg.max_open_positions = risk.max_open_positions
                cfg.max_positions_per_symbol = risk.max_positions_per_symbol
                cfg.max_positions_per_currency = risk.max_positions_per_currency
                cfg.max_open_risk_pct = risk.max_open_risk_pct
                cfg.max_spread_pips = risk.max_spread_pips
                cfg.min_reward_risk = risk.min_reward_risk
                cfg.max_lot_size = risk.max_lot_size
                cfg.max_quote_age_minutes = risk.max_quote_age_minutes
            if "market_data" in targets:
                cfg.market_data_provider = document.market_data.provider
                cfg.max_data_age_multiple = document.market_data.max_data_age_multiple
            if "routing" in targets:
                mode = document.routing.mode
                if mode == "research_only":
                    # Keep the deployment routing; the engine refuses separately.
                    pass
                elif mode == "mt5_only":
                    cfg.broker_routing = "mt5_only"
                elif mode == "ctrader_only":
                    cfg.broker_routing = "ctrader_only"
                elif mode == "hybrid_mt5_primary":
                    cfg.broker_routing = "hybrid"
                    cfg.hybrid_primary = "mt5"
                elif mode == "hybrid_ctrader_primary":
                    cfg.broker_routing = "hybrid"
                    cfg.hybrid_primary = "ctrader"
                self.pending_reconnect.add("routing")
        except Exception:  # pragma: no cover - defensive
            logger.exception("Failed to apply runtime settings", extra={"event": "settings_apply_failed"})
        finally:
            logger.debug("Runtime settings applied", extra={"event": "settings_applied"})


def redact_keys(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Audit-safe echo of a change set."""

    from app.runtime_config.store import redact_for_audit

    return redact_for_audit(payload) or {}


runtime = RuntimeConfig()
