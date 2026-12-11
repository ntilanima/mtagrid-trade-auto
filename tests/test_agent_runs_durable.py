"""Agent runs are durable: history survives a restart and is revalidated on read."""

from __future__ import annotations

from datetime import datetime, timezone

from app.agents.base import PersistentAgentRunStore, load_agent_runs
from app.agents.contracts import AgentRun, EvidenceRef
from app.operations import service


def _run(cycle_id: str = "cycle-durable-1", status: str = "OK") -> AgentRun:
    return AgentRun(
        agent="SKEPTIC",
        cycle_id=cycle_id,
        status=status,
        code="NO_OBJECTION",
        message="no objection",
        evidence=(EvidenceRef(source="strategy", ref="EURUSD:H1"),),
        started_at=datetime(2026, 1, 5, 10, tzinfo=timezone.utc),
        ended_at=datetime(2026, 1, 5, 10, 0, 1, tzinfo=timezone.utc),
        duration_ms=120.0,
    )


def test_a_run_is_written_through_to_the_table(durable_agent_db, session):
    from app.db.models import AgentRunRecord

    run = _run()
    store = PersistentAgentRunStore()
    store.add(run)

    row = session.query(AgentRunRecord).one()
    assert store.persisted is True
    assert row.agent == "SKEPTIC"
    assert row.cycle_id == run.cycle_id
    assert row.status == "OK"
    assert row.payload["code"] == "NO_OBJECTION"


def test_history_survives_a_restart(durable_agent_db):
    PersistentAgentRunStore().add(_run())

    # A new process has an empty memory store; the table is all that remains.
    restarted = PersistentAgentRunStore()
    runs, durable = restarted.latest_with_history(10)

    assert durable is True
    assert [run.cycle_id for run in runs] == ["cycle-durable-1"]
    assert runs[0].evidence[0].ref == "EURUSD:H1"
    assert runs[0].duration_ms == 120.0


def test_snapshot_reads_history_after_memory_is_lost(durable_agent_db):
    from app.intelligence.review import AGENT_RUN_STORE

    AGENT_RUN_STORE.add(_run())
    AGENT_RUN_STORE.runs.clear()

    snapshot = service.intelligence_snapshot(limit=10)

    assert snapshot["persisted"] is True
    assert "durable" in snapshot["source"]
    assert any(
        row["agent"] == "SKEPTIC" and row["cycle_id"] == "cycle-durable-1"
        for row in snapshot["activity"]
    )
    assert snapshot["agents"][2]["runs"] == 1


def test_memory_and_history_are_not_double_counted(durable_agent_db):
    from app.intelligence.review import AGENT_RUN_STORE

    AGENT_RUN_STORE.add(_run())
    runs, _ = AGENT_RUN_STORE.latest_with_history(10)

    assert len([run for run in runs if run.cycle_id == "cycle-durable-1"]) == 1
    assert len([run for run in runs if run.agent == "SKEPTIC"]) == 1


def test_a_corrupt_row_is_skipped_not_guessed(durable_agent_db, session):
    from app.db.models import AgentRunRecord

    session.add(
        AgentRunRecord(
            agent="SCOUT",
            cycle_id="broken",
            status="OK",
            started_at=datetime(2026, 1, 5, tzinfo=timezone.utc),
            ended_at=datetime(2026, 1, 5, tzinfo=timezone.utc),
            payload={"agent": "SCOUT"},  # missing required fields
        )
    )
    session.commit()

    assert load_agent_runs(10) == []


def test_retention_prunes_only_runs_older_than_the_window(durable_agent_db, session):
    from datetime import timedelta

    from app.agents.base import prune_agent_runs
    from app.db.models import AgentRunRecord

    now = datetime.now(timezone.utc)
    session.add_all(
        [
            AgentRunRecord(
                agent="SCOUT",
                cycle_id="old",
                status="OK",
                started_at=now - timedelta(days=40),
                ended_at=now - timedelta(days=40),
                created_at=now - timedelta(days=40),
                payload=_run(cycle_id="old").to_dict(),
            ),
            AgentRunRecord(
                agent="SCOUT",
                cycle_id="fresh",
                status="OK",
                started_at=now,
                ended_at=now,
                created_at=now,
                payload=_run(cycle_id="fresh").to_dict(),
            ),
        ]
    )
    session.commit()

    assert prune_agent_runs(30) == 1
    remaining = session.query(AgentRunRecord).all()
    assert [row.cycle_id for row in remaining] == ["fresh"]


def test_retention_can_be_disabled(durable_agent_db, session):
    from app.agents.base import prune_agent_runs
    from app.db.models import AgentRunRecord

    session.add(
        AgentRunRecord(
            agent="SCOUT",
            cycle_id="kept",
            status="OK",
            started_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            ended_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            payload=_run(cycle_id="kept").to_dict(),
        )
    )
    session.commit()

    assert prune_agent_runs(0) == 0
    assert session.query(AgentRunRecord).count() == 1


def test_load_is_empty_when_the_table_is_absent():
    """An unmigrated database is a state, not a 500 on the desk."""

    from app.db.database import Base, engine
    from app.db.models import AgentRunRecord

    table = AgentRunRecord.__table__
    Base.metadata.drop_all(bind=engine, tables=[table])
    try:
        assert load_agent_runs(10) == []
    finally:
        Base.metadata.create_all(bind=engine, tables=[table])
