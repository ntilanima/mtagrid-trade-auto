"""The Accounts page switcher is a view control, never an action.

The prototype could switch accounts; the console now can too. These static
checks keep that capability honest without a JavaScript test runner:

1. the switcher and its persisted focus remain in the page, and
2. the page cannot call a mutating endpoint. Switching accounts is a local
   render decision; it must never submit an order, connect a broker, reset a
   ledger or change settings.

See ``docs/SAFETY.md`` for the rule that a dashboard click cannot trade.
"""

from __future__ import annotations

from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "frontend" / "src" / "pages" / "Accounts.jsx"

#: Endpoint helpers that change state. None of them may appear on this page.
MUTATING_HELPERS = (
    "api.post(",
    "api.put(",
    "autotraderConnect(",
    "autotraderDisconnect(",
    "autotraderHalt(",
    "autotraderRelease(",
    "autotraderProtect(",
    "autotraderReconcile(",
    "paperTick(",
    "paperReset(",
    "runBacktest(",
    "updateSettings(",
    "resetSettings(",
    "syncMarketData(",
)


def source() -> str:
    assert PAGE.is_file(), f"Accounts page missing at {PAGE}"
    return PAGE.read_text(encoding="utf-8")


def test_the_accounts_page_offers_a_switchable_focus():
    page = source()

    assert "function AccountSwitcher" in page
    assert "useLocalState(FOCUS_KEY" in page
    assert "aria-pressed={active}" in page
    assert "ISOLATED LEDGERS" in page
    # The focused panel is chosen from the switcher, not hard-coded to paper.
    assert "focusId === 'paper'" in page
    assert "focusId === 'live'" in page


def test_every_focused_panel_reads_that_accounts_own_payload():
    page = source()

    assert "endpoints.paperAccount()" in page
    assert "endpoints.paperPositions()" in page
    assert "endpoints.autotrader()" in page
    # Broker positions and ledger rows are filtered to the selected adapter.
    assert "row.broker === selectedBroker" in page


def test_switching_accounts_cannot_change_state():
    page = source()
    found = [helper for helper in MUTATING_HELPERS if helper in page]

    assert not found, f"Accounts must stay read-only; found mutating calls: {found}"
    assert "No balance is combined, copied or used as a" in page
