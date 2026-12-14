"""The console must not claim a capability the platform forbids — or deny one it has.

Two regressions this file exists to prevent, both of which shipped once:

1. **False copy.** When AM-1 and AM-2 made live trading reachable as a
   conjunction, the console still said "no live account is read or traded by
   this build", "Live MT5 accounts are refused" and "Live routing stays locked".
   A console that lies about the safety model is as dangerous as one that
   over-claims: an operator stops looking for the real gate.
2. **A missing control surface.** Every engine could run, but only one account
   at a time, from a settings panel three clicks deep (`Engines.jsx`).

There is no JavaScript test runner in this repository, so these are static
checks. They assert *where the copy comes from* (the server's posture) rather
than pinning a sentence, so wording may change while the honesty cannot.
"""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "frontend" / "src"

#: Sentences that were true before AM-1/AM-2 and are false now. None may return:
#: each one told the operator a capability did not exist.
STALE_CLAIMS = (
    "not read or traded",
    "Live MT5 accounts are refused",
    "Live routing stays locked",
    "This build cannot place a live order",
    "No live account is read or traded by this build",
    "Hard-locked by policy and by build capability",
    "No live account is read, connected or traded by this deployment",
    "does not support live execution",
    "adapters refuse a live account",
    "live trading stays locked",
    "live trading locked",
    #: M0: two sentences that survived the list above and were still false on a
    #: deployment carrying LIVE_TRADING_ENABLED=true. The mechanism was right; the
    #: inventory was incomplete, which is why this list is now the first thing a
    #: new safety sentence has to get past.
    "Permanently disabled in this build",
    "No live order is possible in this build",
)



def _sources() -> list[Path]:
    assert SRC.is_dir(), f"console source missing at {SRC}"
    return [
        path
        for path in SRC.rglob("*")
        if path.suffix in {".jsx", ".js"} and "__tests__" not in path.parts
    ]


def test_no_page_repeats_a_claim_the_platform_has_outgrown():
    offenders: list[str] = []
    for path in _sources():
        text = path.read_text(encoding="utf-8")
        for claim in STALE_CLAIMS:
            if claim in text:
                offenders.append(f"{path.relative_to(SRC)}: {claim!r}")
    assert not offenders, "stale live-trading claims: " + "; ".join(offenders)


def test_a_live_verdict_is_read_from_the_server_not_asserted_by_the_page():
    """M0: the live card and the permission row must read the resolved posture.

    `live_allowed` answers "is this deployment authorised for real money?";
    `live_execution_allowed` answers "could an order be sent right now?", which
    also needs ``TRADING_MODE=live``. A page that renders the first and claims the
    second misreports the safety model — that was the P0-3 finding.
    """

    panel = (SRC / "pages" / "settings" / "panels.jsx").read_text(encoding="utf-8")
    centre = (SRC / "pages" / "settings" / "SettingsCentre.jsx").read_text(encoding="utf-8")

    for text, name in ((panel, "panels.jsx"), (centre, "SettingsCentre.jsx")):
        assert "live_execution_allowed" in text, f"{name} does not read the resolved live permission"
    # The label is a control since M0, and the panel must be able to explain it.
    assert "trading_mode_allows_live" in panel
    assert "paper_live_conflict_reasons" in panel


def test_every_page_that_speaks_about_live_reads_the_servers_posture():

    """A live claim must have an address: `/api/status.live_trading`."""

    pages = {
        "pages/Accounts.jsx",
        "pages/Brokers.jsx",
        "pages/Automation.jsx",
        "pages/settings/panels.jsx",
        "pages/settings/AccountRegistryPanel.jsx",
        "components/SafetyPanel.jsx",
    }
    for relative in sorted(pages):
        text = (SRC / relative).read_text(encoding="utf-8")
        assert "live_trading" in text, f"{relative} does not read the live posture"
    # The blocking reasons are shown, not summarised into an opaque "no".
    assert "blocking_reasons" in (SRC / "pages" / "Accounts.jsx").read_text(encoding="utf-8")
    assert "blocking_reasons" in (SRC / "pages" / "Brokers.jsx").read_text(encoding="utf-8")


def test_the_fleet_page_controls_many_engines_and_nothing_else():
    page = SRC / "pages" / "Engines.jsx"
    assert page.is_file(), "the engine fleet page is missing"
    text = page.read_text(encoding="utf-8")

    # It is a real control surface: one engine list plus the bulk route.
    assert "endpoints.engineStatus()" in text
    assert "endpoints.enginesBulk(" in text
    assert "endpoints.emergencyStopEngines(" in text
    # And it is not an order ticket: no side, size, price or close helper.
    for forbidden in ("autotraderTicket", "autotraderClose", "paperTick", "runBacktest"):
        assert forbidden not in text, f"the fleet page must not call {forbidden}"
    # The independence claim is stated, because "start all" is N workers.
    assert "Article 2" in text


def test_the_fleet_page_is_reachable_from_the_navigation():
    app = (SRC / "App.jsx").read_text(encoding="utf-8")
    assert "id: 'engines'" in app
    #: Pages are lazy-loaded; the reference is an import expression either way.
    assert "./pages/Engines.jsx" in app
    assert "case 'engines':" in app


def test_a_live_oauth_exchange_carries_the_risk_acknowledgement():
    """The exchange writes the first credential blob, so it must carry the flag."""

    api = (SRC / "lib" / "api.js").read_text(encoding="utf-8")
    panel = (SRC / "pages" / "settings" / "AccountRegistryPanel.jsx").read_text(
        encoding="utf-8"
    )

    assert "acknowledge_live" in api
    assert "acknowledgeLive" in api
    # The panel collects the acknowledgement and passes it to the exchange.
    assert "setAcknowledgeLive" in panel
    assert "endpoints.oauthExchange(" in panel
    assert "acknowledgeLive" in panel


def test_the_console_can_edit_an_account_without_retiring_it():
    panel = (SRC / "pages" / "settings" / "AccountRegistryPanel.jsx").read_text(
        encoding="utf-8"
    )
    assert "function AccountEditForm" in panel
    assert "endpoints.updateAccount(" in panel
    # Identity fields stay fixed: the server refuses them and the form says so.
    assert "environment and broker are fixed" in panel


def test_the_safety_strip_quotes_the_servers_live_notice():
    """The strip must quote `/api/status.live_trading`, never assert a capability.

    It used to say the build could not execute live at all, which was false from
    AM-2 onward.  The text now comes from the server's ``notice``.
    """

    text = (SRC / "components" / "SafetyPanel.jsx").read_text(encoding="utf-8")
    assert "live?.notice" in text
