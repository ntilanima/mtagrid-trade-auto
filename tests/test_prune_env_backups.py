"""``scripts/prune_env_backups.py`` — the check destroys nothing, ``--apply`` shreds.

The environment snapshots under ``backups/`` hold the whole deployment
environment, credentials included. These tests pin the three rules that make the
script safe to run from a terminal or a cron job: it never prints a value, it
never writes without ``--apply``, and it never touches a file outside the backups
directory (or a database dump inside it).
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "prune_env_backups.py"

#: A value that must never appear in the script's output.
SENTINEL = "tok-SENTINEL-never-printed"


def _script():
    spec = importlib.util.spec_from_file_location("prune_env_backups", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _snapshot(path: Path, *, modified: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "APP_ENV=demo\n"
        f"CTRADER_ACCESS_TOKEN={SENTINEL}\n"
        "CTRADER_CLIENT_SECRET=client-secret-value\n"
        "CTRADER_ACCOUNT_ID=99000123\n"
        "TZ=UTC\n",
        encoding="utf-8",
    )
    os.utime(path, (modified, modified))
    return path


def _reference(tmp_path: Path, *, extra: str | None = None) -> Path:
    """The stand-in for the live ``.env``: same credential key names."""

    path = tmp_path / "reference.env"
    body = (
        "CTRADER_ACCESS_TOKEN=" + SENTINEL + "\n"
        "CTRADER_CLIENT_SECRET=client-secret-value\n"
        "CTRADER_ACCOUNT_ID=99000123\n"
    )
    if extra:
        body += f"{extra}=retired-value\n"
    path.write_text(body, encoding="utf-8")
    return path


def _tree(tmp_path: Path) -> Path:
    """Five env snapshots inside the root, plus two files that must survive."""

    root = tmp_path / "backups"
    _snapshot(root / ".env.telegram-20260101-000000.bak", modified=1_700_000_000)
    _snapshot(root / "20260101-010101" / ".env.mt5-transport", modified=1_700_000_100)
    _snapshot(root / "20260102-020202" / ".env.mt5-transport", modified=1_700_000_200)
    _snapshot(root / "20260103-030303" / ".env.mt5-transport", modified=1_700_000_300)
    _snapshot(tmp_path / ".env", modified=1_700_000_400)  # the live file itself
    (root / "20260101-010101" / "db.sql.gz").write_bytes(b"not an env file")
    return root


def test_the_check_destroys_nothing_and_still_reports_the_work(tmp_path, capsys):
    root = _tree(tmp_path)

    assert _script().main(["--backups", str(root)]) == 1

    out = capsys.readouterr().out
    assert "would be shredded" in out
    assert "Nothing was removed" in out
    # Every snapshot is still on disk; the report named the keys, not values.
    assert len(list(root.rglob(".env*"))) == 4
    assert "CTRADER_ACCESS_TOKEN" in out
    assert SENTINEL not in out


def test_apply_keeps_the_newest_snapshots_and_shreds_the_rest(tmp_path, capsys):
    root = _tree(tmp_path)
    newest = [
        root / "20260103-030303" / ".env.mt5-transport",
        root / "20260102-020202" / ".env.mt5-transport",
    ]
    older = [
        root / "20260101-010101" / ".env.mt5-transport",
        root / ".env.telegram-20260101-000000.bak",
    ]

    assert _script().main(
        ["--backups", str(root), "--apply", "--require-in", str(_reference(tmp_path))]
    ) == 0

    for path in newest:
        assert path.exists()
    for path in older:
        assert not path.exists()
    # A database dump inside the root and the live environment file are never
    # candidates, whatever the retention window says.
    assert (root / "20260101-010101" / "db.sql.gz").exists()
    assert (tmp_path / ".env").exists()
    assert SENTINEL not in capsys.readouterr().out


def test_an_emptied_snapshot_directory_is_removed_but_the_root_is_kept(
    tmp_path, capsys
):
    root = tmp_path / "backups"
    _snapshot(root / "20260101-010101" / ".env.mt5-transport", modified=1_700_000_000)
    _snapshot(root / "20260102-020202" / ".env.mt5-transport", modified=1_700_000_100)

    assert _script().main(
        [
            "--backups",
            str(root),
            "--keep",
            "0",
            "--apply",
            "--require-in",
            str(_reference(tmp_path)),
        ]
    ) == 0

    # The directory that only held a snapshot is gone; the root itself stays.
    assert root.exists()
    assert list(root.iterdir()) == []


def test_all_shreds_every_snapshot(tmp_path, capsys):
    root = _tree(tmp_path)

    assert _script().main(
        [
            "--backups",
            str(root),
            "--all",
            "--apply",
            "--require-in",
            str(_reference(tmp_path)),
        ]
    ) == 0

    assert list(root.rglob(".env*")) == []
    assert (root / "20260101-010101" / "db.sql.gz").exists()
    assert (tmp_path / ".env").exists()
    assert SENTINEL not in capsys.readouterr().out


def test_a_wide_keep_window_reports_that_there_is_nothing_to_do(tmp_path, capsys):
    root = _tree(tmp_path)

    assert _script().main(["--backups", str(root), "--keep", "10"]) == 0

    out = capsys.readouterr().out
    assert "Nothing to remove" in out
    assert len(list(root.rglob(".env*"))) == 4


def test_a_missing_backups_directory_is_not_an_error(tmp_path, capsys):
    missing = tmp_path / "nope"

    assert _script().main(["--backups", str(missing)]) == 0

    assert "no backups directory" in capsys.readouterr().out


def test_the_json_report_carries_key_names_only(tmp_path, capsys):
    root = _tree(tmp_path)

    assert _script().main(["--backups", str(root), "--json"]) == 1

    body = json.loads(capsys.readouterr().out)
    assert body["action"] == "check"
    assert body["found"] == 4
    assert body["destroyed"] == []
    keys = body["kept"][0]["credential_keys"]
    assert "CTRADER_ACCESS_TOKEN" in keys
    assert "TZ" not in keys


def test_the_json_fields_the_healthcheck_reads_are_stable(tmp_path, capsys):
    """`scripts/healthcheck.sh` parses `found`, `selected` and `kept`.

    "Nothing to prune" and "nothing exists" are different facts, so the
    operator-facing summary is built from these three fields; they must keep
    meaning what the health check prints.
    """

    root = _tree(tmp_path)

    assert _script().main(["--backups", str(root), "--json"]) == 1

    body = json.loads(capsys.readouterr().out)
    assert body["found"] == 4  # every snapshot, kept or not
    assert len(body["selected"]) == 2  # what --apply would shred
    assert len(body["kept"]) == 2  # the rollback window


def test_a_path_that_escapes_the_root_is_refused(tmp_path, capsys):
    """Defence in depth: selection never yields a path outside the root."""

    script = _script()
    root = tmp_path / "backups"
    root.mkdir()
    outside = _snapshot(tmp_path / ".env.elsewhere", modified=1_700_000_000)

    assert script._contained(root, outside) is False
    assert script._contained(root, root / ".env.inside") is True


def test_the_last_copy_of_a_secret_is_never_destroyed(tmp_path, capsys):
    """A rotated key that the live file no longer has keeps its snapshot alive."""

    root = tmp_path / "backups"
    retired = _snapshot(
        root / "20260101-010101" / ".env.mt5-transport", modified=1_700_000_000
    )
    # This snapshot holds a credential the reference file no longer names.
    retired.write_text(
        retired.read_text(encoding="utf-8") + "RETIRED_BROKER_SECRET=old-value\n",
        encoding="utf-8",
    )
    _snapshot(root / "20260102-020202" / ".env.mt5-transport", modified=1_700_000_100)
    _snapshot(root / "20260103-030303" / ".env.mt5-transport", modified=1_700_000_200)

    assert _script().main(
        [
            "--backups",
            str(root),
            "--all",
            "--apply",
            "--require-in",
            str(_reference(tmp_path)),
        ]
    ) == 0

    out = capsys.readouterr().out
    assert retired.exists()
    assert "retained" in out
    assert "RETIRED_BROKER_SECRET" in out
    assert list(root.rglob(".env*")) == [retired]


def test_without_a_reference_file_nothing_credential_bearing_is_shredded(
    tmp_path, capsys
):
    """A missing ``--require-in`` is the safe failure: nothing is destroyed."""

    root = _tree(tmp_path)

    assert _script().main(
        [
            "--backups",
            str(root),
            "--all",
            "--apply",
            "--require-in",
            str(tmp_path / "absent.env"),
        ]
    ) == 0

    assert len(list(root.rglob(".env*"))) == 4
    assert "retained" in capsys.readouterr().out
