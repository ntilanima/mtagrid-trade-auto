"""The console renders server data, not browser-local or invented account figures.

There is no JavaScript test runner in this repository, so these are static
checks. They guard the three ways an account surface can stop being an account
surface:

1. reading a balance, equity or position from browser storage;
2. hard-coding a monetary value into a row;
3. inventing a value with ``Math.random``.

The only browser-local values that are legitimate are the credentials in
``lib/api.js``, the device fingerprint in ``components/LoginDialog.jsx`` and the
selected account tab in ``pages/Accounts.jsx`` (a UI preference, not a figure).

**This is a provenance claim, not an isolation claim.** The deployment is
single-owner: ``docs/AUTH.md`` §7 states that a user sees every account in the
deployment ``owner_scope`` and that there is no "this user may only see account
X". Every user of one deployment therefore sees the same owner's accounts; the
figures are still the server's, never the browser's.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "frontend" / "src"

#: Browser storage is legitimate for a device label, never for a figure.
STORAGE = re.compile(r"\b(?:localStorage|sessionStorage)\b")
#: A literal money value in a field named balance/equity is fabricated data.
MONEY_LITERAL = re.compile(r"\b(?:balance|equity)\s*:\s*-?\d")
RANDOM = re.compile(r"\bMath\.random\s*\(")
MOCK_IMPORT = re.compile(
    r"\b(?:from|import)\s*['\"][^'\"]*(?:mock|fixture|fake)[^'\"]*['\"]", re.IGNORECASE
)

#: A page that only delegates to a child which owns the fetch (Settings is a
#: one-line shell around SettingsCentre). Every other page must name its source.
DELEGATING_PAGES = {"Settings.jsx"}


def _surface() -> list[Path]:
    assert SRC.is_dir(), f"console source missing at {SRC}"
    return sorted(
        path
        for path in list((SRC / "pages").rglob("*.jsx"))
        + list((SRC / "components").rglob("*.jsx"))
        if path.is_file()
    )


def test_no_data_page_reads_browser_storage() -> None:
    offenders: list[str] = []
    for path in _surface():
        if path.name == "LoginDialog.jsx":
            # A stable, non-secret device label so one browser can be revoked.
            continue
        if STORAGE.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(SRC)))
    assert not offenders, (
        "browser storage used on a data surface (only LoginDialog may read the "
        "device label): " + ", ".join(offenders)
    )


def test_no_data_page_hardcodes_a_money_value() -> None:
    offenders: list[str] = []
    for path in _surface():
        text = path.read_text(encoding="utf-8")
        for match in MONEY_LITERAL.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            offenders.append(f"{path.relative_to(SRC)}:{line}: {match.group(0)!r}")
    assert not offenders, "hard-coded balance/equity literal: " + "; ".join(offenders)


def test_no_data_page_invents_a_value() -> None:
    offenders: list[str] = []
    for path in _surface():
        if path.name == "LoginDialog.jsx":
            # The device fingerprint is a label, not a trading figure.
            continue
        if RANDOM.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(SRC)))
    assert not offenders, "Math.random on a data surface: " + ", ".join(offenders)


def test_no_data_page_imports_a_mock_or_fixture() -> None:
    offenders: list[str] = []
    for path in _surface():
        if MOCK_IMPORT.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(SRC)))
    assert not offenders, "mock/fixture import on a data surface: " + ", ".join(offenders)


def test_every_page_names_a_server_source_or_delegates() -> None:
    """A page cannot be a static table of numbers: it names its fetch or shell."""

    offenders: list[str] = []
    for path in sorted((SRC / "pages").glob("*.jsx")):
        if path.name in DELEGATING_PAGES:
            continue
        text = path.read_text(encoding="utf-8")
        if not any(token in text for token in ("useApi(", "endpoints.", "status")):
            offenders.append(path.name)
    assert not offenders, (
        "page has no server source and is not a known delegating shell: "
        + ", ".join(offenders)
    )
