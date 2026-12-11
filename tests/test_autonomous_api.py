"""HTTP surface for the autonomous trading service.

The service is process-wide and bound to the app's supervisor during lifespan,
so these assertions are about the shape of the response and the refusal for an
unknown account — not about starting a real engine (covered by the service and
lifecycle tests).
"""

from __future__ import annotations


def test_autonomous_status_reports_service_state(client):
    response = client.get("/api/autonomous")
    assert response.status_code == 200
    body = response.json()
    assert "enabled" in body
    assert "running" in body
    assert isinstance(body["engines"], list)
    assert "running_count" in body
    assert "errors" in body


def test_autonomous_reconcile_returns_a_report(client):
    response = client.post("/api/autonomous/reconcile")
    assert response.status_code == 200
    body = response.json()
    for key in ("started", "already_running", "skipped", "failed"):
        assert key in body


def test_enabling_an_unknown_account_is_a_404(client):
    response = client.post("/api/autonomous/accounts/does-not-exist/enable")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "ENGINE_NOT_FOUND"


def test_disabling_an_unknown_account_is_a_404(client):
    response = client.post("/api/autonomous/accounts/does-not-exist/disable")
    assert response.status_code == 404
