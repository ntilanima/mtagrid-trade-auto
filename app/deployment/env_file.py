"""Read, back up and atomically rewrite a deployment environment file.

This is the **only** implementation of ".env rewriting" in the repository. The
operator CLI (`scripts/declare_live_transport.py`) and the admin API
(`POST /api/deployment/mt5-transport`) both call it, so a change made from the
console and a change made from a shell produce the same file, the same backup and
the same failure modes.

Rules, all of them about being reversible:

* a timestamped copy is taken **before** the new file is written, and that copy
  is ``0600`` like the file it came from;
* the new file is written to a temporary name and moved into place, so a crash
  cannot leave a half-written secret;
* unchanged content means no write and no backup;
* the file is created ``0600`` where POSIX modes exist;
* the caller is told whether the write happened — never left to assume it did.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

__all__ = [
    "DEFAULT_BACKUPS",
    "EnvFileError",
    "EnvWrite",
    "check_writable",
    "read_values",
    "rewrite_env",
]

#: Repository-root ``backups/`` — the same directory the CLI has always used.
DEFAULT_BACKUPS = Path(__file__).resolve().parents[2] / "backups"


class EnvFileError(RuntimeError):
    """The environment file cannot be rewritten as asked, with a stable code."""

    code = "ENV_FILE_UNWRITABLE"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code


@dataclass(frozen=True)
class EnvWrite:
    """What a rewrite did. ``backup`` is ``None`` when nothing changed."""

    path: Path
    changed: bool
    backup: Path | None


def _key_of(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    return stripped.split("=", 1)[0].strip()


def read_values(path: Path | str) -> dict[str, str]:
    """Every ``KEY=value`` in the file, last one wins. Comments are ignored.

    Values are returned as written. A caller that must not leak a secret has to
    redact it itself — this function is for comparing, not for reporting.
    """

    values: dict[str, str] = {}
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        key = _key_of(line)
        if key:
            values[key] = line.strip().split("=", 1)[1]
    return values


def check_writable(path: Path | str) -> tuple[bool, str]:
    """Whether this process could rewrite ``path``, and why not when it could not.

    A read-only container is the case this exists for: the answer must be
    "no, and here is why", not a failed write after the operator has already
    clicked something.
    """

    target = Path(path)
    if target.is_dir():
        return False, "the path is a directory"
    parent = target.parent if str(target.parent) else Path(".")
    if not parent.exists():
        return False, f"the directory {parent} does not exist"
    if not os.access(parent, os.W_OK):
        return False, f"the directory {parent} is not writable by this process"
    if target.exists():
        if not os.access(target, os.W_OK):
            return False, "the file exists but is not writable by this process"
        return True, "writable"
    return True, "the file does not exist yet; it will be created"


def rewrite_env(
    path: Path | str,
    changes: dict[str, str],
    *,
    label: str,
    backups_root: Path | None = None,
) -> EnvWrite:
    """Set ``KEY=value`` lines in place, appending any that are missing.

    Returns :class:`EnvWrite`. ``changed=False`` means the file already said what
    was requested and nothing was touched.

    ``backups_root`` defaults to :data:`DEFAULT_BACKUPS` **at call time**, not at
    import time: a default argument is bound once, which made the module
    attribute a test monkeypatches silently ineffective — the suite wrote its
    snapshots into the repository's real ``backups/`` directory.
    """

    root = DEFAULT_BACKUPS if backups_root is None else Path(backups_root)
    target = Path(path)
    try:
        original = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise EnvFileError(
            f"cannot read {target}: {type(exc).__name__}", code="ENV_FILE_UNREADABLE"
        ) from exc

    seen: set[str] = set()
    out: list[str] = []
    for line in original.splitlines():
        key = _key_of(line)
        if key in changes:
            out.append(f"{key}={changes[key]}")
            seen.add(key)
        else:
            out.append(line)
    missing = {key: value for key, value in changes.items() if key not in seen}
    if missing:
        out.append("")
        out.append(f"# --- {label} (deployment) ---")
        out.extend(f"{key}={value}" for key, value in missing.items())

    updated = "\n".join(out).rstrip("\n") + "\n"
    if updated == original:
        return EnvWrite(path=target, changed=False, backup=None)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup = root / stamp / f".env.{label}"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target, backup)
    # The copy is exactly as secret as the original: a permissive umask must not
    # decide who can read the tokens. ``scripts/prune_env_backups.py`` owns the
    # retention side of the same problem.
    try:
        os.chmod(backup, 0o600)
    except OSError:  # pragma: no cover - hosts without POSIX modes
        pass

    temporary = target.with_suffix(target.suffix + ".new")
    try:
        temporary.write_text(updated, encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except OSError as exc:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise EnvFileError(
            f"cannot write {target}: {type(exc).__name__}",
            code="ENV_FILE_UNWRITABLE",
        ) from exc
    return EnvWrite(path=target, changed=True, backup=backup)
