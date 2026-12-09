"""The console shell: sidebar grouping, the jump palette, and detail drawers.

There is no JavaScript test runner in this repository, so these are static
checks of structure and wiring — the same kind ``test_console_navigation.py``
uses. Three surfaces here can go quietly dishonest, which is why they are pinned:

1. **A nav entry with no group** drops out of a grouped sidebar, so a page exists
   in the router and nowhere an operator can click;
2. **A "jump to page" accelerator that can also act.** The palette reads
   ``NAV_ITEMS`` and calls navigation only: it never imports the API layer, so it
   cannot place, close, halt or release anything;
3. **A detail drawer that invents a record.** The drawers render the row the
   server sent, including the fields the table has no column for.
"""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "frontend" / "src"


def _file(relative: str) -> str:
    path = SRC / relative
    assert path.is_file(), f"console source missing at {path}"
    return path.read_text(encoding="utf-8")


def _nav_items() -> list[tuple[str, str]]:
    app = _file("App.jsx")
    block = re.search(r"const NAV_ITEMS = \[(.*?)\n\];", app, re.S)
    assert block is not None, "NAV_ITEMS not found in App.jsx"
    return re.findall(r"\{ id: '([^']+)'[^\n]*?group: '([A-Z]+)' \}", block.group(1))


def test_every_nav_item_declares_a_group_the_sidebar_knows():
    """A page with no group would vanish from a grouped sidebar."""

    items = _nav_items()
    assert len(items) == 23, f"expected 23 pages, parsed {items}"

    groups_block = re.search(r"const NAV_GROUPS = \[(.*?)\];", _file("App.jsx"), re.S)
    assert groups_block is not None, "NAV_GROUPS not found in App.jsx"
    known = set(re.findall(r"'([A-Z]+)'", groups_block.group(1)))

    assert {group for _, group in items} <= known, "a nav item names a group the sidebar does not render"
    # Every group that is declared has at least one page, or it would render a
    # heading with nothing under it.
    assert known == {group for _, group in items}


def test_the_sidebar_and_the_mobile_drawer_share_one_nav_renderer():
    app = _file("App.jsx")

    assert "function NavLinks(" in app
    # Two call sites: the desktop sidebar and the phone drawer. Two copies of this
    # markup drifted before, so a change to one was a bug in the other.
    assert app.count("<NavLinks") == 2
    assert "groupNavItems(" in app
    # The group labels are headings, not buttons: they navigate nowhere.
    assert "uppercase tracking-widest text-muted" in app


def test_the_jump_palette_can_only_navigate():
    """It reads the nav list and calls back; it cannot reach the API layer."""

    palette = _file("components/CommandPalette.jsx")

    for forbidden in ("lib/api.js", "endpoints.", "fetch(", "api.post", "api.get"):
        assert forbidden not in palette, f"the palette must not call {forbidden}"
    assert "onNavigate" in palette
    assert "navigation only" in palette.lower()

    app = _file("App.jsx")
    assert "import CommandPalette from './components/CommandPalette.jsx';" in app
    # Fed from the same NAV_ITEMS the sidebar draws: one list, no second truth.
    assert "items={NAV_ITEMS}" in app
    # ⌘K and Ctrl+K both reach it, and only when a modifier is held.
    assert "event.metaKey || event.ctrlKey" in app
    assert "event.key.toLowerCase() === 'k'" in app


def test_the_palette_is_a_real_dialog():
    palette = _file("components/CommandPalette.jsx")

    assert 'role="dialog"' in palette
    assert 'aria-modal="true"' in palette
    assert 'role="listbox"' in palette and 'role="option"' in palette
    assert 'role="combobox"' in palette
    # Escape closes it and focus returns to whatever had it.
    assert "event.key === 'Escape'" in palette
    assert "restoreRef.current.focus()" in palette


def test_the_alert_count_counts_only_actionable_severities():
    app = _file("App.jsx")

    assert "ALERT_SEVERITIES" in app
    assert "'warning', 'error', 'critical'" in app
    # ``info`` is recorded but must not keep a badge alive forever.
    assert "'info'" not in app.split("ALERT_SEVERITIES", 1)[1].split(";", 1)[0]
    # The number comes from the server's event log; only the marker is local.
    assert "endpoints.notificationEvents" in app
    assert "mtg.alerts.seenAt" in app
    assert "useLocalState" in app


def test_the_drawer_is_one_shared_primitive_with_a_real_contract():
    ui = _file("components/ui.jsx")

    assert "export function Drawer(" in ui
    assert 'role="dialog"' in ui
    assert 'aria-modal="true"' in ui
    # Escape closes, Tab cannot leave, focus goes back to the row that opened it.
    assert "event.key === 'Escape'" in ui
    assert "event.key !== 'Tab'" in ui
    assert "restoreRef.current.focus()" in ui
    # The page behind must not scroll while the sheet is open.
    assert "document.body.style.overflow" in ui

    # Every page that shows a record uses it rather than growing its own overlay.
    for page in ("pages/Signals.jsx", "pages/Logs.jsx", "pages/ExecutionCentre.jsx"):
        assert "Drawer" in _file(page), f"{page} does not use the shared drawer"


def test_an_unknown_reading_is_drawn_as_unknown_not_as_zero():
    """A cap or a consumption the payload did not report is not 0%."""

    ui = _file("components/ui.jsx")
    usage = ui.split("export function UsageBar(", 1)[1]
    assert "'unknown'" in usage
    # The bar only gets a width when both sides are finite numbers.
    assert "Number.isFinite(usedNumber)" in usage
    assert "Number.isFinite(limitNumber)" in usage
    assert 'role="progressbar"' in usage
    assert "aria-valuenow" in usage


def test_stat_tiles_can_say_where_their_number_came_from():
    ui = _file("components/ui.jsx")

    assert "export function StatTile({ label, value, sub, tone = 'neutral', mono = true, title, source })" in ui
    assert "Source: ${source}" in ui

    # And the pages that show money or limits use it, instead of leaving the
    # provenance in a footnote.
    assert 'source="POLICY"' in _file("pages/Risk.jsx")
    assert 'source="BROKER"' in _file("pages/ExecutionCentre.jsx")
    assert 'source="PAPER LEDGER"' in _file("pages/Risk.jsx")


def test_the_execution_pipeline_reports_stages_it_can_prove():
    page = _file("pages/ExecutionCentre.jsx")

    assert "function PipelineStrip(" in page
    assert "Boundary pipeline" in page
    # A stage nothing recorded says so; it does not turn green.
    assert "'UNKNOWN'" in page
    assert "lifecycle log unavailable" in page
    assert "nothing here is predicted" in page


def test_the_console_still_reports_the_live_posture_from_the_server():
    """The palette and the drawers are presentation; posture still has an address."""

    app = _file("App.jsx")

    assert "status.data?.live_trading?.authorised" in app
    assert "liveAuthorised ? 'LIVE AUTHORISED' : 'LIVE LOCKED'" in app
