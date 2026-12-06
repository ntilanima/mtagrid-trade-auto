"""Persistence for runtime settings and their audit trail."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import SessionLocal
from app.db.models import AppSetting, SettingsAudit

__all__ = [
    "META_KEY",
    "SettingsStore",
    "redact_for_audit",
]

META_KEY = "__meta__"
#: Values replaced before an audit row is written. Nothing in the editable
#: schema is a secret today; the list exists so a future field cannot leak by
#: accident.
SENSITIVE_HINTS = ("secret", "token", "password", "api_key", "key")


def _is_sensitive(name: str) -> bool:
    lowered = name.lower()
    return any(hint in lowered for hint in SENSITIVE_HINTS)


def redact_for_audit(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a copy safe to store and export."""

    if payload is None:
        return None
    redacted: dict[str, Any] = {}
    for key, value in payload.items():
        if _is_sensitive(key):
            redacted[key] = "***REDACTED***" if value not in (None, "", []) else value
        else:
            redacted[key] = value
    return redacted


class SettingsStore:
    """Reads/writes the runtime document; never touches deployment settings."""

    def __init__(self, session_factory: sessionmaker[Session] | None = None) -> None:
        self._session_factory = session_factory or SessionLocal

    def _session(self) -> Session:
        return self._session_factory()

    # --- document -----------------------------------------------------
    def load(self) -> dict[str, dict[str, Any]]:
        session = self._session()
        try:
            rows = session.execute(select(AppSetting)).scalars().all()
            return {row.key: dict(row.value or {}) for row in rows}
        finally:
            session.close()

    def version(self) -> int:
        session = self._session()
        try:
            row = session.get(AppSetting, META_KEY)
            if row is None:
                return 0
            return int((row.value or {}).get("version", 0))
        finally:
            session.close()

    # --- one named key (non-section documents) ------------------------
    #: A non-section document (the Telegram credential, for example) lives under
    #: its own key. These helpers deliberately do **not** bump ``__meta__.version``:
    #: changing a notification channel is not a change to the runtime-settings
    #: document, and bumping its version would make the console report a settings
    #: edit that never happened.
    def load_key(self, key: str) -> dict[str, Any]:
        session = self._session()
        try:
            row = session.get(AppSetting, key)
            return dict(row.value or {}) if row is not None else {}
        finally:
            session.close()

    def save_key(self, key: str, value: dict[str, Any], *, actor: str) -> None:
        session = self._session()
        try:
            row = session.get(AppSetting, key)
            if row is None:
                row = AppSetting(key=key, value=value, version=1, updated_by=actor)
                session.add(row)
            else:
                row.value = value
                row.version = int(row.version or 0) + 1
                row.updated_by = actor
                row.updated_at = datetime.now(timezone.utc)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def delete_key(self, key: str) -> bool:
        session = self._session()
        try:
            row = session.get(AppSetting, key)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def save_section(
        self,
        section: str,
        values: dict[str, Any],
        *,
        actor: str,
    ) -> int:
        """Persist one section and bump the document version."""

        session = self._session()
        try:
            row = session.get(AppSetting, section)
            if row is None:
                row = AppSetting(key=section, value=values, version=1, updated_by=actor)
                session.add(row)
            else:
                row.value = values
                row.version = int(row.version or 0) + 1
                row.updated_by = actor
                row.updated_at = datetime.now(timezone.utc)

            meta = session.get(AppSetting, META_KEY)
            if meta is None:
                meta = AppSetting(key=META_KEY, value={"version": 1}, version=1, updated_by=actor)
                session.add(meta)
                version = 1
            else:
                version = int((meta.value or {}).get("version", 0)) + 1
                meta.value = {"version": version}
                meta.version = version
                meta.updated_by = actor
                meta.updated_at = datetime.now(timezone.utc)
            session.commit()
            return version
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def delete_section(self, section: str, *, actor: str) -> int:
        session = self._session()
        try:
            row = session.get(AppSetting, section)
            if row is not None:
                session.delete(row)
            meta = session.get(AppSetting, META_KEY)
            if meta is None:
                meta = AppSetting(key=META_KEY, value={"version": 1}, version=1, updated_by=actor)
                session.add(meta)
                version = 1
            else:
                version = int((meta.value or {}).get("version", 0)) + 1
                meta.value = {"version": version}
                meta.version = version
                meta.updated_by = actor
                meta.updated_at = datetime.now(timezone.utc)
            session.commit()
            return version
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # --- audit --------------------------------------------------------
    def record(
        self,
        *,
        setting: str,
        old_value: dict[str, Any] | None,
        new_value: dict[str, Any] | None,
        actor: str,
        source: str,
        validation: str,
        detail: str = "",
    ) -> None:
        session = self._session()
        try:
            session.add(
                SettingsAudit(
                    setting=setting[:96],
                    old_value=redact_for_audit(old_value),
                    new_value=redact_for_audit(new_value),
                    actor=actor[:64],
                    source=source[:32],
                    validation=validation[:16],
                    detail=detail[:240],
                )
            )
            session.commit()
        except Exception:  # auditing must never break the caller's decision
            session.rollback()
            raise
        finally:
            session.close()

    def recent_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        session = self._session()
        try:
            rows = session.execute(
                select(SettingsAudit)
                .order_by(SettingsAudit.created_at.desc(), SettingsAudit.id.desc())
                .limit(max(1, limit))
            ).scalars()
            return [
                {
                    "id": row.id,
                    "setting": row.setting,
                    "old_value": row.old_value,
                    "new_value": row.new_value,
                    "actor": row.actor,
                    "source": row.source,
                    "validation": row.validation,
                    "detail": row.detail,
                    "created_at": row.created_at.isoformat(),
                }
                for row in rows
            ]
        finally:
            session.close()

    def audit_count(self) -> int:
        session = self._session()
        try:
            return len(session.execute(select(SettingsAudit.id)).all())
        finally:
            session.close()
