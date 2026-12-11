"""The four Intelligence & Operations read models and their controlled writes.

The properties that matter:

1. Agent cards report real runs and say UNAVAILABLE when there are none.
2. A rejected order never shows a completed execution stage.
3. Health never reports UNKNOWN as HEALTHY, and a missing calendar is visible.
4. An incident acknowledgement is persisted in the append-only log; a resume
   request changes no trading state (kill switch and live lock stay as they were).
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.agents.contracts import AgentRun
from app.db.models import ExecutionEvent, ExecutionRecord


def _order(db, **overrides) -> ExecutionRecord:
    values = dict(
        account_id="acc-ops-1",
        client_order_id="coid-ops-1",
        broker="mt5",
        symbol="EURUSD",
        side="BUY",
        volume=0.1,
        stop_price=1.095,
        target_price=1.11,
        status="rejected",
        mode="demo",
        request={"strategy": "fake", "timeframe": "H1", "entry_price": 1.1},
    )
    values.update(overrides)
    row = ExecutionRecord(**values)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_intelligence_reports_the_nine_components_and_unavailable_agents(client):
    body = client.get("/api/operations/intelligence").json()

    names = [agent["name"] for agent in body["agents"]]
    assert names == [
        "SCOUT",
        "ANALYST",
        "SKEPTIC",
        "RISK",
        "PORTFOLIO GUARD",
        "SUPERVISOR",
        "DATA GUARD",
        "EXECUTOR",
        "LOGGER",
    ]
    assert "agent_runs" in body["source"]
    assert body["persisted"] is True
    matrix = {row["agent"]: row for row in body["authority_matrix"]}
    assert matrix["SCOUT"]["discover"] is True and matrix["SCOUT"]["execute"] is False
    assert matrix["SKEPTIC"]["veto"] is True
    assert matrix["EXECUTOR"]["execute"] is True and matrix["EXECUTOR"]["approve"] is False
    # No run was supplied, so an intelligence agent cannot claim to be healthy.
    scout = next(row for row in body["agents"] if row["name"] == "SCOUT")
    assert scout["status"] == "UNAVAILABLE"


def test_deterministic_components_are_reported_from_execution_events(client, session):
    session.add_all(
        [
            ExecutionEvent(
                account_id="acc-ops-1",
                client_order_id="coid-ops-1",
                broker="mt5",
                stage="data",
                outcome="ok",
                code="DATA_APPROVED",
                message="the data guard approved this bar series",
            ),
            ExecutionEvent(
                account_id="acc-ops-1",
                client_order_id="coid-ops-1",
                broker="mt5",
                stage="risk",
                outcome="ok",
                code="RISK_APPROVED",
                message="risk approved 0.10 lots",
            ),
            ExecutionEvent(
                account_id="acc-ops-1",
                client_order_id="coid-ops-1",
                broker="mt5",
                stage="portfolio",
                outcome="ok",
                code="PORTFOLIO_APPROVED",
                message="the portfolio guard approved this order",
            ),
            ExecutionEvent(
                account_id="acc-ops-1",
                client_order_id="coid-ops-1",
                broker="mt5",
                stage="authorisation",
                outcome="ok",
                code="AUTHORISATION_VERIFIED",
                message="authorisation verified",
            ),
            ExecutionEvent(
                account_id="acc-ops-1",
                client_order_id="coid-ops-1",
                broker="mt5",
                stage="acknowledgement",
                outcome="ok",
                code="ORDER_ACCEPTED",
                message="broker accepted the order",
            ),
            ExecutionEvent(
                account_id="acc-ops-1",
                client_order_id="coid-ops-1",
                broker="mt5",
                stage="reconciliation",
                outcome="uncertain",
                code="BROKER_POSITION_MISSING",
                message="the position is absent from the broker",
            ),
        ]
    )
    session.commit()

    body = client.get("/api/operations/intelligence").json()
    cards = {row["name"]: row for row in body["agents"]}

    assert body["execution_events_available"] is True
    assert cards["RISK"]["status"] == "COMPLETED"
    assert cards["RISK"]["completed"] == 1
    assert cards["RISK"]["last_activity"]
    assert cards["SUPERVISOR"]["status"] == "COMPLETED"
    assert cards["EXECUTOR"]["status"] == "COMPLETED"
    assert cards["LOGGER"]["status"] == "DEGRADED"
    assert cards["LOGGER"]["failed"] == 1
    assert cards["PORTFOLIO GUARD"]["status"] == "COMPLETED"
    assert cards["DATA GUARD"]["status"] == "COMPLETED"

    # Lifecycle evidence appears in the same stream as the agent runs.
    streamed = {(row["agent"], row["source"]) for row in body["activity"]}
    assert ("DATA GUARD", "EXECUTION LEDGER") in streamed
    assert ("PORTFOLIO GUARD", "EXECUTION LEDGER") in streamed
    assert ("RISK", "EXECUTION LEDGER") in streamed
    assert ("EXECUTOR", "EXECUTION LEDGER") in streamed


def test_intelligence_uses_a_real_run_record(client):
    from app.intelligence.review import AGENT_RUN_STORE

    run = AgentRun(
        agent="SCOUT",
        cycle_id="cycle-ops-1",
        status="BLOCKED",
        code="EVENT_RISK",
        message="high-impact event within 24h",
        started_at=datetime(2026, 1, 5, tzinfo=timezone.utc),
        ended_at=datetime(2026, 1, 5, 0, 0, 1, tzinfo=timezone.utc),
        duration_ms=12.5,
        deterministic=True,
    )
    before = len(AGENT_RUN_STORE.runs)
    AGENT_RUN_STORE.add(run)
    try:
        body = client.get("/api/operations/intelligence").json()
        scout = next(row for row in body["agents"] if row["name"] == "SCOUT")
        assert scout["status"] == "BLOCKED"
        assert scout["blocked"] >= 1
        assert body["active_cycle_id"] == "cycle-ops-1"
        assert any(event["agent"] == "SCOUT" for event in body["activity"])
    finally:
        del AGENT_RUN_STORE.runs[before:]


def test_pipeline_reconstructs_stages_and_never_shows_a_rejected_order_executed(client, session):
    order = _order(session)
    session.add_all(
        [
            ExecutionEvent(
                account_id=order.account_id,
                client_order_id=order.client_order_id,
                broker=order.broker,
                stage="signal",
                outcome="info",
                symbol=order.symbol,
                side=order.side,
                code="SIGNAL",
                message="signal produced",
            ),
            ExecutionEvent(
                account_id=order.account_id,
                client_order_id=order.client_order_id,
                broker=order.broker,
                stage="risk",
                outcome="rejected",
                symbol=order.symbol,
                side=order.side,
                code="MAX_TRADE_RISK",
                message="risk refused",
            ),
        ]
    )
    session.commit()

    body = client.get("/api/operations/pipeline").json()

    assert body["stage_order"][0] == "SCOUT"
    trade = next(row for row in body["trades"] if row["trade_id"] == "mt5:coid-ops-1")
    stages = {row["stage"]: row["status"] for row in trade["stages"]}
    assert stages["ANALYST"] == "completed"
    assert stages["RISK"] == "rejected"
    # A rejected order must not show an EXECUTOR or a completed LOGGER stage.
    assert stages["EXECUTOR"] == "not_recorded"
    assert stages["LOGGER"] == "not_recorded"
    assert trade["status"] == "rejected"
    assert body["summary"]["rejected"] >= 1


def test_pipeline_filters_by_symbol(client, session):
    _order(session, client_order_id="coid-eur", symbol="EURUSD")
    _order(session, client_order_id="coid-gbp", symbol="GBPUSD", status="submitted")

    body = client.get("/api/operations/pipeline?symbol=GBPUSD").json()

    assert [row["instrument"] for row in body["trades"]] == ["GBPUSD"]


def test_health_never_reports_unknown_as_healthy(client):
    body = client.get("/api/operations/health").json()

    assert body["overall"] in {"HEALTHY", "DEGRADED", "CRITICAL", "UNKNOWN"}
    assert body["services"]
    assert body["performance"]["cpu_percent"] is None
    # The CPU/memory exporter is absent, so these are unavailable, not zero.
    assert body["performance"]["memory_percent"] is None
    calendar_service = next(row for row in body["services"] if row["name"] == "economic_calendar")
    assert calendar_service["state"] in {"HEALTHY", "DEGRADED"}
    if calendar_service["state"] == "DEGRADED":
        assert body["overall"] != "HEALTHY"
        assert body["calendar"]["status"]["available"] is False
    assert body["automation"]["live_authorised"] is False


def test_calendar_unavailability_is_alerted_once_per_window(client, session):
    from app.db.models import NotificationEvent

    for _ in range(3):
        client.get("/api/operations/health")

    rows = session.query(NotificationEvent).filter(
        NotificationEvent.event == "market_data_failure"
    ).all()
    calendar_rows = [row for row in rows if (row.fields or {}).get("component") == "economic_calendar"]
    assert len(calendar_rows) == 1
    assert calendar_rows[0].severity == "warning"


def test_incidents_are_derived_from_durable_records(client):
    body = client.get("/api/operations/incidents").json()

    assert "notification_events" in body["source"]
    ids = [row["incident_id"] for row in body["incidents"]]
    # The configured calendar has no key in this environment, so its unavailability
    # is a real operational incident, not a fabricated one.
    assert "calendar:economic_events" in ids
    assert body["actions"]["acknowledge"] is True
    assert "never releases" in body["actions"]["request_resume"]


def test_acknowledging_an_incident_is_persisted_and_auditable(client):
    target = "calendar:economic_events"

    response = client.post(
        f"/api/operations/incidents/{target}/acknowledge",
        json={"result": "investigated", "note": "operator checked the feed"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"] == "investigated"
    assert body["action_id"]
    assert body["changes_trading_state"] is False

    again = client.get("/api/operations/incidents").json()
    incident = next(row for row in again["incidents"] if row["incident_id"] == target)
    assert incident["status"] == "INVESTIGATING"
    assert incident["acknowledgement"]["result"] == "investigated"
    assert any(row["incident_id"] == target for row in again["recovery_history"])
    assert incident["persisted"] is True
    assert again["persisted"] is True


def test_incidents_and_actions_are_first_class_durable_rows(client, session):
    from app.db.models import IncidentRecord, RecoveryActionRecord

    target = "calendar:economic_events"
    client.post(
        f"/api/operations/incidents/{target}/acknowledge",
        json={"result": "contained", "note": "feed key rotated"},
    )
    client.post(
        "/api/operations/recovery-requests",
        json={"action": "health_recheck", "note": "verify feed"},
    )

    incident = session.get(IncidentRecord, target)
    assert incident is not None
    assert incident.status == "INVESTIGATING"
    assert incident.recovery_status == "ACKNOWLEDGED"

    actions = session.query(RecoveryActionRecord).order_by(RecoveryActionRecord.id).all()
    assert [row.action for row in actions] == ["acknowledge", "health_recheck"]
    assert actions[0].incident_id == target
    assert actions[0].actor
    assert actions[1].incident_id is None
    assert all(row.changes_trading_state is False for row in actions)


def test_acknowledging_an_unknown_incident_is_a_404(client):
    response = client.post(
        "/api/operations/incidents/does-not-exist/acknowledge",
        json={"result": "investigated"},
    )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "INCIDENT_NOT_FOUND"


def test_incident_detail_pages_the_full_action_history(client):
    target = "calendar:economic_events"
    for result, note in (
        ("investigated", "opened"),
        ("contained", "feed isolated"),
        ("resolved", "feed restored"),
    ):
        response = client.post(
            f"/api/operations/incidents/{target}/acknowledge",
            json={"result": result, "note": note},
        )
        assert response.status_code == 200, response.text

    # A recovery request has no incident and must not appear in this history.
    client.post(
        "/api/operations/recovery-requests",
        json={"action": "health_recheck", "note": "global check"},
    )

    first = client.get(f"/api/operations/incidents/{target}?page=1&limit=2")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["incident"]["incident_id"] == target
    assert body["incident"]["status"] == "RESOLVED"
    assert body["incident"]["acknowledgement"]["result"] == "resolved"
    assert body["pagination"] == {
        "page": 1,
        "limit": 2,
        "total": 3,
        "pages": 2,
        "has_next": True,
        "has_previous": False,
        "filters": {"action": "", "actor": ""},
    }
    assert [row["note"] for row in body["actions"]] == ["feed restored", "feed isolated"]
    assert all(row["action"] == "acknowledge" for row in body["actions"])
    assert all(row["changes_trading_state"] is False for row in body["actions"])
    assert all(row["actor"] for row in body["actions"])

    second = client.get(f"/api/operations/incidents/{target}?page=2&limit=2").json()
    assert second["pagination"]["page"] == 2
    assert second["pagination"]["has_next"] is False
    assert second["pagination"]["has_previous"] is True
    assert [row["note"] for row in second["actions"]] == ["opened"]

    beyond = client.get(f"/api/operations/incidents/{target}?page=9&limit=2").json()
    assert beyond["actions"] == []
    assert beyond["pagination"]["total"] == 3
    assert beyond["pagination"]["has_next"] is False


def test_incident_detail_filters_actions_by_type_and_actor(client, session):
    from app.db.models import RecoveryActionRecord

    target = "calendar:economic_events"
    for result in ("investigated", "contained"):
        client.post(
            f"/api/operations/incidents/{target}/acknowledge",
            json={"result": result},
        )
    session.add(
        RecoveryActionRecord(
            incident_id=target,
            action="health_recheck",
            actor="ops@example.com",
            result="recorded",
            note="manual check",
        )
    )
    session.commit()

    by_type = client.get(
        f"/api/operations/incidents/{target}?action=acknowledge"
    ).json()
    assert by_type["pagination"]["total"] == 2
    assert all(row["action"] == "acknowledge" for row in by_type["actions"])
    assert by_type["pagination"]["filters"]["action"] == "acknowledge"

    by_actor = client.get(
        f"/api/operations/incidents/{target}?actor=ops@example"
    ).json()
    assert by_actor["pagination"]["total"] == 1
    assert by_actor["actions"][0]["actor"] == "ops@example.com"
    assert by_actor["pagination"]["filters"]["actor"] == "ops@example"

    combined = client.get(
        f"/api/operations/incidents/{target}?action=health_recheck&actor=ops"
    ).json()
    assert combined["pagination"]["total"] == 1

    # LIKE wildcards are escaped, not interpreted from operator input.
    wildcard = client.get(f"/api/operations/incidents/{target}?actor=%25").json()
    assert wildcard["pagination"]["total"] == 0


def test_incident_detail_is_scoped_to_one_incident(client, session):
    from app.db.models import NotificationEvent

    first = "calendar:economic_events"
    client.post(
        f"/api/operations/incidents/{first}/acknowledge",
        json={"result": "investigated", "note": "calendar only"},
    )
    # Create a second, unrelated incident from a durable alert.
    session.add(
        NotificationEvent(
            event="broker_disconnected",
            severity="error",
            category="broker",
            message="broker test incident",
        )
    )
    session.commit()

    body = client.get(f"/api/operations/incidents/{first}?limit=50").json()
    assert body["pagination"]["total"] == 1
    assert [row["note"] for row in body["actions"]] == ["calendar only"]
    assert all(row["action"] == "acknowledge" for row in body["actions"])


def test_incident_detail_unknown_id_is_404(client):
    response = client.get("/api/operations/incidents/notification:does-not-exist")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "INCIDENT_NOT_FOUND"


def test_incident_detail_rejects_bad_pagination(client):
    target = "calendar:economic_events"

    assert client.get(f"/api/operations/incidents/{target}?page=0").status_code == 422
    assert client.get(f"/api/operations/incidents/{target}?limit=201").status_code == 422


def test_resolving_an_incident_sets_its_durable_status(client, session):
    from app.db.models import IncidentRecord

    target = "calendar:economic_events"
    response = client.post(
        f"/api/operations/incidents/{target}/acknowledge",
        json={"result": "resolved"},
    )
    assert response.status_code == 200
    incident = session.get(IncidentRecord, target)
    assert incident.status == "RESOLVED"
    assert incident.recovery_status == "RESOLVED"


def test_a_resume_request_changes_no_trading_state(client):
    before = client.get("/api/status").json()

    response = client.post(
        "/api/operations/recovery-requests",
        json={"action": "request_resume", "note": "please resume automation"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["changes_trading_state"] is False
    after = client.get("/api/status").json()
    assert after["kill_switch"] == before["kill_switch"]
    assert after["live_trading"]["authorised"] is False
    assert after["execution"]["real_money_authorised"] is False


def test_an_unsupported_recovery_action_is_rejected(client):
    response = client.post(
        "/api/operations/recovery-requests",
        json={"action": "release_kill_switch"},
    )
    assert response.status_code == 422
