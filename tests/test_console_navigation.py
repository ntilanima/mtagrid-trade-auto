"""Navigation and onboarding: the console must not send an operator in circles.

Three gaps this file keeps closed, all of them navigation rather than authority:

1. **No way into a settings tab.** Every instruction that named a tab
   ("Configure in settings", "Add one in Settings → Account registry") landed on
   *General*, because the tab was local state with no entry point. Pages now pass
   ``{ tab }`` and ``SettingsCentre`` honours it.
2. **Four-step onboarding with a step everybody forgot.** The engine record was a
   separate ceremony after credentials, so a created account looked tradable
   while ``/api/engines`` had never heard of it. Creation registers the engine
   (proved in ``tests/test_accounts.py``); the console shows what is left.
3. **Accounts collapsing into five broker+environment scopes.** Two accounts of
   one broker were one row, one tab, one readiness verdict. Both the Command
   Centre and the Accounts switcher are now keyed by account id.

These are static checks: there is no JavaScript test runner in this repository.
They assert structure and wiring, not sentences.
"""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "frontend" / "src"


def _page(relative: str) -> str:
    path = SRC / relative
    assert path.is_file(), f"console page missing at {path}"
    return path.read_text(encoding="utf-8")


def test_settings_centre_honours_a_requested_tab():
    centre = _page("pages/settings/SettingsCentre.jsx")

    # The request is validated against the real tab list before it is used.
    assert "focus?.tab" in centre
    assert "TABS.some((item) => item.id === focus?.tab)" in centre
    # It is honoured through the same unsaved-changes guard as a click.
    assert "setPendingTab(requestedTab)" in centre


def test_the_pages_that_name_a_tab_actually_pass_it():
    assert "navigate('settings', { tab: 'strategy' })" in _page("pages/Strategies.jsx")
    assert "navigate('settings', { tab: 'risk' })" in _page("pages/Risk.jsx")
    for relative in ("pages/Accounts.jsx", "pages/Brokers.jsx", "pages/CommandCentre.jsx"):
        assert "tab: 'account-registry'" in _page(relative), relative


def test_account_creation_also_registers_the_engine():
    routes = (
        Path(__file__).resolve().parent.parent / "app" / "api" / "routes_accounts.py"
    ).read_text(encoding="utf-8")

    create = routes.split('@router.post("", status_code=201)', 1)[1]
    create = create.split("@router.get", 1)[0]
    # The engine is registered inside the create route, and a refusal is reported
    # on the payload rather than losing the account that now exists.
    assert "service.register_engine(created[\"id\"]" in create
    assert "engine_registration_error" in create
    assert "engine_registered_on_create" in create


def test_the_registry_panel_shows_what_is_still_missing():
    panel = _page("pages/settings/AccountRegistryPanel.jsx")

    assert "function BringUpChecklist" in panel
    assert "<BringUpChecklist" in panel
    # A tick comes from the payload, not from having clicked something.
    assert "account.credentials?.present" in panel
    assert "account.status === 'verified'" in panel
    assert "account.live_trading_authorised" in panel


def test_the_command_centre_is_keyed_by_account_not_by_broker_scope():
    centre = _page("pages/CommandCentre.jsx")

    # One row per registered account, with the readiness read per account.
    assert "accounts.map((account) =>" in centre
    assert "id: account.id" in centre
    assert "endpoints.accountReadiness(" in centre
    # The scope map that collapsed two accounts into one row must not come back.
    assert "`${account.broker}_${account.environment}`,\n      account," not in centre
    # A scope with no account still gets a row, so live scopes stay visible.
    assert "no registered account" in centre


def test_the_accounts_switcher_lists_every_registered_account():
    page = _page("pages/Accounts.jsx")

    # Every registered account gets its own chip, and that chip is selectable.
    assert "id: `registry:${account.id}`" in page
    assert "`registry:${row.id}` === focusId" in page
    assert "focusId?.startsWith('registry:')" in page
    # Selecting one reads that account's own session on request, and says so.
    assert "endpoints.accountSnapshot(" in page
    assert "Read this account" in page
    # Switching is still a view: the page may not mutate anything.
    for forbidden in ("api.post(", "api.put(", "api.del("):
        assert forbidden not in page, f"Accounts must stay read-only; found {forbidden}"
