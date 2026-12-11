"""Readiness, metrics and the consolidated status view."""

from __future__ import annotations


def test_readiness_reports_every_check(client):
    response = client.get("/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert set(body["checks"]) == {
        "database",
        "market_data",
        "kill_switch",
        "execution_authorisation",
        "automation",
    }
    assert body["checks"]["automation"]["ok"] in (True, False)
    assert body["automation"]["state"] in ("ready", "idle", "halted")
    assert body["checks"]["database"]["ok"] is True
    assert body["authorisation"]["real_money_authorised"] is False
    assert body["kill_switch"]["halted"] is False


def test_liveness_and_health_are_cheap_and_public(client):
    assert client.get("/livez").json()["status"] == "ok"
    assert client.get("/healthz").json()["status"] == "ok"
    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert health["live_trading_enabled"] is False
    assert health["execution_enabled"] is False


def test_metrics_expose_counters_and_safety_gauges(client):
    body = client.get("/metrics").json()
    assert "counters" in body and "gauges" in body
    assert body["gauges"]["kill_switch_halted"] == 0
    assert body["gauges"]["live_trading_authorised"] == 0
    assert body["uptime_seconds"] >= 0


def test_status_is_one_read_only_view_of_the_safety_posture(client):
    body = client.get("/api/status").json()
    for key in (
        "environment",
        "trading_mode",
        "safety",
        "live_trading",
        "execution",
        "kill_switch",
        "market_data",
        "risk_policy",
        "paper",
        "database",
        "notifications",
        "security",
    ):
        assert key in body, key
    assert body["live_trading"]["authorised"] is False
    assert "locked" in body["live_trading"]["notice"].lower()
    assert body["risk_policy"]["weekly_loss_limit_pct"] > 0
    assert body["risk_policy"]["max_drawdown_pct"] > 0
    assert body["security"]["api_auth_enabled"] is False
    assert body["notifications"]["monitoring_only"] is True


def test_the_kill_switch_is_visible_in_status_after_halting(client):
    client.post("/api/autotrader/halt", json={"reason": "ops drill"})
    body = client.get("/api/status").json()
    assert body["kill_switch"]["halted"] is True
    assert body["kill_switch"]["reason"] == "ops drill"
    assert client.get("/metrics").json()["gauges"]["kill_switch_halted"] == 1


def test_status_reports_automation_from_the_account_scopes(client):
    """The header chip reads this: not the kill switch alone, never paper."""

    body = client.get("/api/status").json()
    automation = body["automation"]

    # Nothing is connected and the autotrade opt-in is off in this deployment,
    # so a released kill switch must not read as readiness.
    assert automation["state"] == "idle"
    assert automation["label"] == "AUTOMATION IDLE"
    assert "NO_BROKER_SESSION" in automation["reasons"]
    assert automation["accounts"]["ready"] == []
    assert automation["paper_included"] is False
    assert "paper" not in automation["accounts"]["ready"]
    # Paper is available in this deployment, and still does not make it ready.
    assert body["paper"]["available"] is True


def test_a_halt_outranks_readiness_in_the_status_payload(client):
    client.post("/api/autotrader/halt", json={"reason": "ops drill"})

    automation = client.get("/api/status").json()["automation"]

    assert automation["state"] == "halted"
    assert automation["label"] == "TRADING HALTED"
    client.post("/api/autotrader/release", json={"confirmation": "RELEASE"})
