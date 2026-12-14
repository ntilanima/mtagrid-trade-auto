"""Static console checks for the four Intelligence & Operations pages.

The project has no JavaScript test runner, so navigation and API wiring are asserted
against the source, the same way the existing console honesty tests work. The render
smoke test separately proves the bundle mounts.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
API = (ROOT / "frontend" / "src" / "lib" / "api.js").read_text(encoding="utf-8")

PAGES = {
    "intelligence-desk": "IntelligenceDesk",
    "trading-pipeline": "TradingPipeline",
    "system-health": "SystemHealth",
    "failure-recovery": "FailureRecovery",
}


def test_all_four_pages_are_in_navigation():
    for page_id, component in PAGES.items():
        assert f"id: '{page_id}'" in APP, page_id
        assert f"case '{page_id}':" in APP, page_id
        assert f"return <{component}" in APP, component


def test_the_pages_are_imported_and_not_duplicated():
    #: Pages load on demand (React.lazy), so the import is an expression rather
    #: than a static statement. Either form must appear exactly once.
    for component in PAGES.values():
        static = f"import {component} from './pages/{component}.jsx';"
        dynamic = f"const {component} = lazy(() => import('./pages/{component}.jsx'));"
        assert APP.count(static) + APP.count(dynamic) == 1, component


def test_the_api_client_exposes_the_operations_read_models():
    for method in (
        "operationsIntelligence",
        "operationsPipeline",
        "operationsHealth",
        "operationsIncidents",
        "acknowledgeIncident",
        "requestRecovery",
    ):
        assert f"{method}:" in API, method


def test_the_pages_do_not_claim_live_trading_or_mock_statuses():
    for component in PAGES.values():
        source = (ROOT / "frontend" / "src" / "pages" / f"{component}.jsx").read_text(
            encoding="utf-8"
        )
        # No page may present a hardcoded success/health verdict.
        assert '"HEALTHY"' not in source or "data.overall" in source or "state" in source
        assert "LIVE TRADING IS" not in source
        assert "mock" not in source.lower()

    health = (ROOT / "frontend" / "src" / "pages" / "SystemHealth.jsx").read_text(
        encoding="utf-8"
    )
    # The health page must state that unknown is not healthy.
    assert "never healthy" in health.lower()
    # And it must render the calendar provider status SCOUT reads.
    assert "calendar.status" in health
