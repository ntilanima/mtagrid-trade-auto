#!/usr/bin/env python3
"""Find and destroy plaintext environment snapshots sitting under ``backups/``.

Why this exists
---------------
:mod:`app.deployment.env_file` takes a timestamped copy of the environment file
before every rewrite (``scripts/declare_live_transport.py`` and
``POST /api/deployment/mt5-transport``), and earlier phases left hand-made
``.env.<topic>.bak`` copies beside them. Every one of those files holds the
**whole** environment: broker access tokens, client secrets, the credential
encryption key and the API key in clear text. ``backups/`` is git-ignored, so
nothing of this reaches the repository — but the copies still sit on disk, and a
plain ``rm`` leaves the bytes recoverable.

Usage (from the repository root, venv active):

    python scripts/prune_env_backups.py                 # report (default)
    python scripts/prune_env_backups.py --keep 1 --apply
    python scripts/prune_env_backups.py --all --apply

Rules:

* ``--check`` is the default and destroys nothing, ever;
* ``--apply`` keeps the ``--keep`` newest snapshots (a rollback point) and
  shreds the rest; ``--all`` shreds every snapshot instead;
* a snapshot is **retained** while it names a credential key that the reference
  file (``--require-in``, default ``./.env``) does not have, so a rotated or
  removed secret is never destroyed along with its last copy; a missing
  reference file means nothing credential-bearing is shredded;
* only regular files whose name starts with ``.env`` **inside** the backups
  directory are eligible — a database dump or an unrelated file is never
  touched, and a path that resolves outside the root is refused;
* the script never prints a value from any file it inspects. It reports the
  path, the size, the mode and the *names* of the credential keys present.

Exit codes: ``0`` there is nothing to prune (or the requested pruning is done),
``1`` snapshots exist that ``--apply`` would shred — i.e. outside the ``--keep``
window — so a cron job or CI step can tell "work to do" from "clean". ``--json``
carries ``found`` / ``selected`` / ``kept``, because "nothing to prune" and
"nothing exists" are different facts and ``scripts/healthcheck.sh`` prints both.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BACKUPS = ROOT / "backups"

#: A key whose value is a secret worth shredding the file over. The names are
#: reported; the values never are.
_SECRET_KEY = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|ENCRYPTION_KEY|"
    r"ACCOUNT_ID|CLIENT_ID)",
    re.IGNORECASE,
)


def _key_of(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    return stripped.split("=", 1)[0].strip()


def secret_key_names(path: Path) -> list[str]:
    """The names — never the values — of the credential keys in a file."""

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    names: list[str] = []
    for line in text.splitlines():
        key = _key_of(line)
        if key and _SECRET_KEY.search(key) and key not in names:
            names.append(key)
    return names


def snapshots(root: Path) -> list[Path]:
    """Every ``.env*`` regular file under *root*, newest first."""

    if not root.is_dir():
        return []
    found = [
        entry
        for entry in root.rglob(".env*")
        if entry.is_file() and not entry.is_symlink()
    ]
    return sorted(found, key=lambda item: item.stat().st_mtime, reverse=True)


def select(items: list[Path], *, keep: int, everything: bool) -> list[Path]:
    """Which snapshots to destroy: all of them, or all but the newest *keep*."""

    if everything:
        return list(items)
    return list(items[max(keep, 0) :])


def _contained(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def destroy(path: Path) -> str:
    """Overwrite *path* before removing it. Returns how it was destroyed."""

    shred = shutil.which("shred")
    if shred:
        result = subprocess.run(
            [shred, "--remove", "--zero", "--iterations=1", "--force", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return "shredded"
        return f"shred failed ({result.returncode}): {result.stderr.strip()[:120]}"
    try:
        path.unlink()
    except OSError as exc:  # pragma: no cover - defensive
        return f"unlink failed: {type(exc).__name__}"
    return "unlinked (shred is not installed)"


def _tidy(parent: Path, root: Path) -> None:
    """Remove the snapshot's directory when shredding emptied it, never *root*."""

    try:
        if parent.resolve() != root.resolve() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:  # pragma: no cover - a race or a permission oddity
        pass


def inventory(root: Path) -> list[dict]:
    """The report rows: no value from any file is ever included."""

    rows = []
    for path in snapshots(root):
        try:
            stat = path.stat()
        except OSError:
            continue
        rows.append(
            {
                "path": str(path),
                "bytes": stat.st_size,
                "mode": oct(stat.st_mode & 0o777),
                "modified": int(stat.st_mtime),
                "credential_keys": secret_key_names(path),
            }
        )
    return rows


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Report or shred plaintext environment snapshots under backups/ "
            "(checks first; destroys nothing without --apply)"
        )
    )
    parser.add_argument(
        "--backups",
        default=str(DEFAULT_BACKUPS),
        help="the backups directory to scan (default: ./backups)",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=2,
        help="newest snapshots to keep as a rollback point (default: 2)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="destroy every snapshot instead of keeping the newest ones",
    )
    parser.add_argument(
        "--require-in",
        default=str(ROOT / ".env"),
        help=(
            "a snapshot is retained while it names a credential key this file "
            "does not have (default: ./.env)"
        ),
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--apply", action="store_true", help="shred the snapshots this run selected"
    )
    action.add_argument(
        "--check", action="store_true", help="report only (the default)"
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    root = Path(args.backups).expanduser()

    if not root.is_dir():
        message = f"no backups directory at {root}; nothing to prune"
        if args.json:
            print(json.dumps({"ok": True, "backups": str(root), "note": message}))
        else:
            print(message)
        return 0

    rows = inventory(root)
    all_paths = [Path(row["path"]) for row in rows]
    chosen = select(all_paths, keep=args.keep, everything=args.all)
    destroyed: list[dict] = []
    retained: list[dict] = []

    reference = Path(args.require_in).expanduser()
    known = set(secret_key_names(reference)) if reference.is_file() else set()

    if args.apply:
        for path in chosen:
            row = next((item for item in rows if item["path"] == str(path)), {})
            if not _contained(root, path):
                retained.append(
                    {"path": str(path), "reason": "refused: outside the backups root"}
                )
                continue
            missing = [
                key for key in row.get("credential_keys", []) if key not in known
            ]
            if missing:
                # Never destroy the last copy of a secret, even when the
                # retention window says the file is stale.
                retained.append(
                    {
                        "path": str(path),
                        "reason": (
                            f"names keys {reference} does not: "
                            + ", ".join(missing)
                        ),
                    }
                )
                continue
            destroyed.append(
                {
                    "path": str(path),
                    "result": destroy(path),
                    "credential_keys": row.get("credential_keys", []),
                }
            )
            _tidy(path.parent, root)

    kept = [row for row in rows if Path(row["path"]) not in chosen]
    still_exists = [row["path"] for row in destroyed if Path(row["path"]).exists()]
    report = {
        "backups": str(root),
        "action": "apply" if args.apply else "check",
        "reference": str(reference),
        "found": len(rows),
        "kept": kept,
        "selected": [str(path) for path in chosen],
        "destroyed": destroyed,
        "retained": retained,
        "still_exists": still_exists,
    }

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"scanned {root}: {len(rows)} environment snapshot(s)")
        for row in rows:
            keys = ", ".join(row["credential_keys"]) or "no credential key names"
            print(f"  {row['mode']}  {row['bytes']:>7}B  {row['path']}")
            print(f"              holds: {keys}")
        if not rows:
            print("  nothing to prune")
        if args.apply:
            for row in destroyed:
                print(f"  {row['result']}: {row['path']}")
            for row in retained:
                print(f"  retained: {row['path']}")
                print(f"            {row['reason']}")
            if report["still_exists"]:
                print("  STILL PRESENT: " + ", ".join(report["still_exists"]))
            kept_paths = ", ".join(row["path"] for row in kept) or "none"
            print(f"kept {len(kept)} snapshot(s): {kept_paths}")
        elif chosen:
            print(
                f"\n{len(chosen)} snapshot(s) would be shredded; {len(kept)} kept."
            )
            print(
                f"Each one is checked against {reference} first: a snapshot that "
                "names a credential key the live file lacks is retained."
            )
            print("Nothing was removed. Re-run with --apply to destroy them.")
        else:
            print("Nothing to remove: every snapshot is inside the kept window.")

    if args.apply:
        return 0 if not report["still_exists"] else 1
    return 1 if chosen else 0


if __name__ == "__main__":
    raise SystemExit(main())
