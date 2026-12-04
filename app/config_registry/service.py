"""Scoped configuration registry with inheritance, versions and rollback.

One typed definition (``app.runtime_config.schema``) drives validation, the UI's
field metadata and the defaults, so a scoped setting cannot drift from the
setting it overrides.

Precedence, field by field:

    global  ->  broker  ->  account  ->  engine  ->  strategy

A layer stores only the keys it *explicitly* sets.  Everything else keeps
inheriting, which is why an account does not freeze the risk policy on the day
it was created.

The ``global`` layer is not duplicated here: reads come from the runtime settings
document and writes are delegated to ``runtime.update_section``.  There is one
source of truth for global configuration, and it is the existing service.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import (
    ConfigurationEntry,
    ConfigurationRevision,
    TradingAccount,
    TradingEngineRecord,
)
from app.runtime_config.schema import (
    SECTION_LABELS,
    SECTION_MODELS,
    field_metadata,
)
from app.runtime_config.service import SettingsValidationError, runtime

__all__ = [
    "GLOBAL_SCOPE_ID",
    "RECONNECT_SECTIONS",
    "SCOPE_TYPES",
    "ConfigRegistry",
    "ConfigurationError",
    "ConfigurationValidationError",
    "RevisionNotFound",
    "ScopeNotFound",
    "registry",
]

logger = logging.getLogger(__name__)

SCOPE_TYPES = ("global", "broker", "account", "engine", "strategy")
GLOBAL_SCOPE_ID = "*"
#: Sections whose change needs a new broker session before it takes effect.
RECONNECT_SECTIONS = ("routing",)


class ConfigurationError(RuntimeError):
    code = "CONFIGURATION_ERROR"
    status_code = 400

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        errors: list[dict] | None = None,
    ) -> None:
        super().__init__(message)
        if code:
            self.code = code
        self.errors = errors or []


class ScopeNotFound(ConfigurationError):
    code = "CONFIGURATION_SCOPE_NOT_FOUND"
    status_code = 404


class ConfigurationValidationError(ConfigurationError):
    code = "CONFIGURATION_INVALID"
    status_code = 422


class RevisionNotFound(ConfigurationError):
    code = "CONFIGURATION_REVISION_NOT_FOUND"
    status_code = 404


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


class ConfigRegistry:
    """Read, preview, write, version and roll back scoped configuration."""

    def __init__(
        self,
        session_factory: sessionmaker[Session] | None = None,
        *,
        config: Settings | None = None,
    ) -> None:
        self._session_factory = session_factory or SessionLocal
        self.config = config or settings

    def _session(self) -> Session:
        return self._session_factory()

    # --- validation helpers -------------------------------------------
    @staticmethod
    def _section_model(section: str):
        model = SECTION_MODELS.get(section)
        if model is None:
            raise ScopeNotFound(
                f"unknown settings section {section!r}", code="UNKNOWN_SECTION"
            )
        return model

    def _check_scope(self, scope_type: str, scope_id: str) -> tuple[str, str]:
        kind = (scope_type or "").strip().lower()
        if kind not in SCOPE_TYPES:
            raise ScopeNotFound(
                f"scope type must be one of {SCOPE_TYPES}", code="UNKNOWN_SCOPE_TYPE"
            )
        value = (scope_id or "").strip()
        if kind == "global":
            return kind, GLOBAL_SCOPE_ID
        if not value or value == GLOBAL_SCOPE_ID:
            raise ConfigurationError(
                f"scope {kind} requires an id", code="SCOPE_ID_REQUIRED"
            )
        return kind, value

    @staticmethod
    def _restart_fields(section: str) -> list[str]:
        return [
            row["name"] for row in field_metadata(section) if row["requires_restart"]
        ]

    @staticmethod
    def _format_errors(section: str, exc: ValidationError) -> list[dict]:
        rows: list[dict] = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error.get("loc", ()) if part != "body")
            rows.append(
                {
                    "field": f"{section}.{location}" if location else section,
                    "message": str(error.get("msg", "invalid value")),
                }
            )
        return rows

    def _validate_values(self, section: str, values: dict[str, Any]):
        model = self._section_model(section)
        unknown = [key for key in values if key not in model.model_fields]
        if unknown:
            raise ConfigurationValidationError(
                "unknown setting(s): " + ", ".join(sorted(unknown)),
                code="UNKNOWN_SETTING",
                errors=[
                    {"field": key, "message": "not a configurable setting"}
                    for key in sorted(unknown)
                ],
            )
        try:
            return model.model_validate(values)
        except ValidationError as exc:
            raise ConfigurationValidationError(
                f"{section}: one or more values are invalid",
                errors=self._format_errors(section, exc),
            ) from exc

    # --- precedence chain ---------------------------------------------
    def scope_chain(self, scope_type: str, scope_id: str) -> list[tuple[str, str]]:
        """The ordered layers that apply to ``scope_type``/``scope_id``."""

        kind, value = self._check_scope(scope_type, scope_id)
        chain: list[tuple[str, str]] = [("global", GLOBAL_SCOPE_ID)]
        if kind == "global":
            return chain
        if kind == "broker":
            return chain + [("broker", value)]
        if kind == "strategy":
            return chain + [("strategy", value)]

        session = self._session()
        try:
            account: TradingAccount | None = None
            engine: TradingEngineRecord | None = None
            if kind == "account":
                account = session.get(TradingAccount, value)
            elif kind == "engine":
                engine = session.get(TradingEngineRecord, value)
                if engine is not None:
                    account = session.get(TradingAccount, engine.account_id)
            if account is None and engine is None:
                raise ScopeNotFound(
                    f"{kind} scope {value!r} does not exist", code="SCOPE_NOT_FOUND"
                )
            if account is not None:
                chain.append(("broker", account.broker))
                chain.append(("account", account.id))
                if engine is None:
                    engine = session.execute(
                        select(TradingEngineRecord).where(
                            TradingEngineRecord.account_id == account.id
                        )
                    ).scalars().first()
                if engine is not None:
                    chain.append(("engine", engine.engine_id))
                strategy_key = (
                    engine.strategy_key if engine is not None else None
                ) or account.strategy_key
                if strategy_key:
                    chain.append(("strategy", strategy_key))
            elif engine is not None:  # pragma: no cover - account is required
                chain.append(("engine", engine.engine_id))
            return chain
        finally:
            session.close()

    # --- reads --------------------------------------------------------
    @staticmethod
    def _entry(
        session: Session, scope_type: str, scope_id: str, section: str
    ) -> ConfigurationEntry | None:
        return session.execute(
            select(ConfigurationEntry).where(
                ConfigurationEntry.scope_type == scope_type,
                ConfigurationEntry.scope_id == scope_id,
                ConfigurationEntry.section == section,
            )
        ).scalars().first()

    def _resolve_values(
        self, chain: list[tuple[str, str]], section: str
    ) -> tuple[dict[str, Any], dict[str, str], list[dict]]:
        """Merge a chain and validate the result.  Returns values/provenance/layers."""

        self._section_model(section)
        merged: dict[str, Any] = {}
        provenance: dict[str, str] = {}
        layers: list[dict] = []
        session = self._session()
        try:
            for kind, ident in chain:
                if kind == "global":
                    document = runtime.document()
                    values = getattr(document, section).model_dump()
                    merged.update(values)
                    for key in values:
                        provenance[key] = "global:settings"
                    layers.append(
                        {
                            "scope_type": "global",
                            "scope_id": GLOBAL_SCOPE_ID,
                            "version": document.version,
                            "fields": sorted(values),
                            "source": "settings",
                        }
                    )
                    continue
                entry = self._entry(session, kind, ident, section)
                if entry is None:
                    continue
                values = dict(entry.values or {})
                merged.update(values)
                for key in values:
                    provenance[key] = f"{kind}:{ident}"
                layers.append(
                    {
                        "scope_type": kind,
                        "scope_id": ident,
                        "version": entry.version,
                        "fields": sorted(values),
                        "source": "registry",
                        "updated_by": entry.updated_by,
                        "updated_at": _iso(entry.updated_at),
                    }
                )
        finally:
            session.close()
        validated = self._validate_values(section, merged)
        values = validated.model_dump()
        for key in values:
            provenance.setdefault(key, "default")
        return values, provenance, layers

    def resolve(
        self, scope_type: str, scope_id: str, section: str
    ) -> dict[str, Any]:
        """Effective values for a scope, with the source of every field."""

        self._section_model(section)
        chain = self.scope_chain(scope_type, scope_id)
        values, provenance, layers = self._resolve_values(chain, section)
        kind, ident = self._check_scope(scope_type, scope_id)
        restart = sorted(
            key
            for key in self._restart_fields(section)
            if values.get(key) != SECTION_MODELS[section]().model_dump().get(key)
        )
        reconnect = bool(section in RECONNECT_SECTIONS and any(
            layer["scope_type"] == kind and layer["scope_id"] == ident
            for layer in layers
        ))
        status = "restart_required" if restart else (
            "reconnect_required" if reconnect else "applied"
        )
        return {
            "scope": {"type": kind, "id": ident},
            "section": section,
            "label": SECTION_LABELS.get(section, section),
            "values": values,
            "provenance": provenance,
            "overridden": sorted(
                key for key, source in provenance.items() if source != "default"
            ),
            "layers": layers,
            "fields": field_metadata(section),
            "status": status,
            "pending": {"restart": restart, "reconnect": [section] if reconnect else []},
            "generated_at": _iso(_utc_now()),
        }

    def resolve_account(self, account_id: str, section: str) -> dict[str, Any]:
        return self.resolve("account", account_id, section)

    def resolve_account_all(self, account_id: str) -> dict[str, Any]:
        sections = {
            section: self.resolve_account(account_id, section)
            for section in SECTION_MODELS
        }
        return {
            "account_id": account_id,
            "sections": sections,
            "generated_at": _iso(_utc_now()),
        }

    # --- preview ------------------------------------------------------
    def preview(
        self, scope_type: str, scope_id: str, section: str, patch: dict[str, Any]
    ) -> dict[str, Any]:
        """Validate a change without writing it.  Never persists anything."""

        if not isinstance(patch, dict):
            raise ConfigurationError("body must be an object")
        self._section_model(section)
        kind, ident = self._check_scope(scope_type, scope_id)
        current = self.resolve(kind, ident, section)
        proposed = {**current["values"], **patch}
        try:
            validated = self._validate_values(section, proposed)
        except ConfigurationValidationError as exc:
            return {
                "scope": current["scope"],
                "section": section,
                "valid": False,
                "errors": exc.errors,
                "code": exc.code,
                "message": str(exc),
                "wrote": False,
            }
        values = validated.model_dump()
        changed = {
            key: values[key]
            for key in values
            if current["values"].get(key) != values[key]
        }
        restart = sorted(set(changed) & set(self._restart_fields(section)))
        reconnect = section in RECONNECT_SECTIONS and bool(changed)
        return {
            "scope": current["scope"],
            "section": section,
            "valid": True,
            "errors": [],
            "changed": sorted(changed),
            "before": {key: current["values"].get(key) for key in changed},
            "after": changed,
            "requires_restart": restart,
            "requires_reconnect": [section] if reconnect else [],
            "status": (
                "restart_required" if restart else (
                    "reconnect_required" if reconnect else "applied"
                )
            ),
            "wrote": False,
            "note": "Preview only: nothing was stored.",
        }

    # --- writes -------------------------------------------------------
    def _record_revision(
        self,
        session: Session,
        *,
        scope_type: str,
        scope_id: str,
        section: str,
        version: int,
        values: dict | None,
        action: str,
        actor: str,
        source: str,
        note: str = "",
    ) -> None:
        session.add(
            ConfigurationRevision(
                scope_type=scope_type,
                scope_id=scope_id,
                section=section,
                version=version,
                values=values,
                action=action,
                actor=actor[:64],
                source=source[:32],
                note=note[:200],
            )
        )

    def update(
        self,
        scope_type: str,
        scope_id: str,
        section: str,
        patch: dict[str, Any],
        *,
        actor: str = "operator",
        source: str = "api",
        note: str = "",
        action: str = "update",
    ) -> dict[str, Any]:
        """Merge, validate, persist and version one scope's section."""

        if not isinstance(patch, dict) or not patch:
            raise ConfigurationError("a change must set at least one field")
        self._section_model(section)
        kind, ident = self._check_scope(scope_type, scope_id)

        if kind == "global":
            return self._update_global(
                section, patch, actor=actor, source=source, note=note
            )

        chain = self.scope_chain(kind, ident)
        parent_chain = [layer for layer in chain if layer != (kind, ident)]
        parent_values, _, _ = self._resolve_values(parent_chain, section)

        session = self._session()
        try:
            entry = self._entry(session, kind, ident, section)
            current_values = dict(entry.values or {}) if entry else {}
            merged = {**current_values, **patch}
            full = {**parent_values, **merged}
            self._validate_values(section, full)

            if entry is None:
                entry = ConfigurationEntry(
                    scope_type=kind,
                    scope_id=ident,
                    section=section,
                    values=merged,
                    version=1,
                    updated_by=actor[:64],
                )
                session.add(entry)
                version = 1
            else:
                entry.values = merged
                entry.version = int(entry.version or 1) + 1
                entry.updated_by = actor[:64]
                entry.updated_at = _utc_now()
                version = entry.version
            self._record_revision(
                session,
                scope_type=kind,
                scope_id=ident,
                section=section,
                version=version,
                values=merged,
                action=action,
                actor=actor,
                source=source,
                note=note,
            )
            session.commit()
        except ConfigurationValidationError:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

        payload = self.resolve(kind, ident, section)
        payload["version"] = version
        payload["changed"] = sorted(patch)
        payload["saved"] = True
        return payload

    def _update_global(
        self,
        section: str,
        patch: dict[str, Any],
        *,
        actor: str,
        source: str,
        note: str,
    ) -> dict[str, Any]:
        """Delegate to the runtime settings service, then mirror the revision."""

        try:
            result = runtime.update_section(
                section, patch, actor=actor, source=source
            )
        except SettingsValidationError as exc:
            raise ConfigurationValidationError(
                str(exc), errors=exc.errors, code=exc.code
            ) from exc
        session = self._session()
        try:
            self._record_revision(
                session,
                scope_type="global",
                scope_id=GLOBAL_SCOPE_ID,
                section=section,
                version=int(result.get("version", 0)),
                values=dict(patch),
                action="update",
                actor=actor,
                source=source,
                note=note or "delegated to runtime settings",
            )
            session.commit()
        finally:
            session.close()
        payload = self.resolve("global", GLOBAL_SCOPE_ID, section)
        payload["version"] = int(result.get("version", 0))
        payload["changed"] = sorted(result.get("changed") or patch)
        payload["saved"] = True
        payload["delegated_to"] = "/api/settings"
        return payload

    def reset(
        self,
        scope_type: str,
        scope_id: str,
        section: str,
        *,
        actor: str = "operator",
        source: str = "api",
    ) -> dict[str, Any]:
        """Remove this scope's overrides; the layers above take effect again."""

        self._section_model(section)
        kind, ident = self._check_scope(scope_type, scope_id)
        if kind == "global":
            try:
                result = runtime.reset_section(section, actor=actor, source=source)
            except SettingsValidationError as exc:  # pragma: no cover - defensive
                raise ConfigurationValidationError(str(exc), errors=exc.errors) from exc
            session = self._session()
            try:
                self._record_revision(
                    session,
                    scope_type="global",
                    scope_id=GLOBAL_SCOPE_ID,
                    section=section,
                    version=int(result.get("version", 0)),
                    values=None,
                    action="reset",
                    actor=actor,
                    source=source,
                    note="delegated to runtime settings",
                )
                session.commit()
            finally:
                session.close()
            payload = self.resolve("global", GLOBAL_SCOPE_ID, section)
            payload["reset"] = True
            return payload

        session = self._session()
        try:
            entry = self._entry(session, kind, ident, section)
            removed = entry is not None
            version = (int(entry.version or 1) + 1) if entry is not None else 1
            if entry is not None:
                session.delete(entry)
            self._record_revision(
                session,
                scope_type=kind,
                scope_id=ident,
                section=section,
                version=version,
                values=None,
                action="reset",
                actor=actor,
                source=source,
                note="overrides removed",
            )
            session.commit()
        finally:
            session.close()
        payload = self.resolve(kind, ident, section)
        payload["reset"] = True
        payload["removed"] = removed
        return payload

    # --- history ------------------------------------------------------
    def revisions(
        self,
        scope_type: str,
        scope_id: str,
        section: str,
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        self._section_model(section)
        kind, ident = self._check_scope(scope_type, scope_id)
        session = self._session()
        try:
            rows = session.execute(
                select(ConfigurationRevision)
                .where(
                    ConfigurationRevision.scope_type == kind,
                    ConfigurationRevision.scope_id == ident,
                    ConfigurationRevision.section == section,
                )
                .order_by(
                    ConfigurationRevision.version.desc(),
                    ConfigurationRevision.id.desc(),
                )
                .limit(max(1, min(int(limit), 500)))
            ).scalars()
            entries = [
                {
                    "id": row.id,
                    "scope": {"type": row.scope_type, "id": row.scope_id},
                    "section": row.section,
                    "version": row.version,
                    "values": row.values,
                    "action": row.action,
                    "actor": row.actor,
                    "source": row.source,
                    "note": row.note,
                    "created_at": _iso(row.created_at),
                }
                for row in rows
            ]
        finally:
            session.close()
        return {
            "scope": {"type": kind, "id": ident},
            "section": section,
            "count": len(entries),
            "revisions": entries,
        }

    def rollback(
        self, revision_id: int, *, actor: str = "operator", source: str = "api"
    ) -> dict[str, Any]:
        """Re-apply a past revision as a *new* revision."""

        session = self._session()
        try:
            row = session.get(ConfigurationRevision, int(revision_id))
            if row is None:
                raise RevisionNotFound(f"revision {revision_id} does not exist")
            kind, ident = row.scope_type, row.scope_id
            section = row.section
            values = dict(row.values) if row.values else None
        finally:
            session.close()

        if values is None:
            payload = self.reset(kind, ident, section, actor=actor, source=source)
        else:
            payload = self.update(
                kind,
                ident,
                section,
                values,
                actor=actor,
                source=source,
                action="rollback",
                note=f"rollback to revision {revision_id}",
            )
        payload["rolled_back_to"] = int(revision_id)
        return payload


#: One registry per process; it holds no state beyond the config reference.
registry = ConfigRegistry()
