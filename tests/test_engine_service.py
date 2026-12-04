"""Durable engine records: intent, state, ownership and recovery."""

from __future__ import annotations

import pytest

from app.accounts import AccountService
from app.engines.service import EngineService
from app.engines.state import EngineState, EngineStateError, EngineTransitionError


def _engine(service: AccountService, name="Engine account", mode="paper") -> dict:
    account = service.create_account(
        {
            "name": name,
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": mode,
        }
    )
    return service.register_engine(account["id"])


def test_a_registered_engine_starts_stopped_with_a_desired_state(clean_db):
    engine = _engine(AccountService())
    record = EngineService().get(engine["engine_id"])

    assert record["state"] == EngineState.STOPPED
    assert record["desired_state"] == "STOPPED"
    assert record["owner"] == ""
    assert record["ticks"] == 0
    assert record["account"]["name"] == "Engine account"


def test_transitions_are_enforced(clean_db):
    engine = _engine(AccountService())
    service = EngineService()

    service.transition(engine["engine_id"], EngineState.STARTING)
    service.transition(engine["engine_id"], EngineState.RUNNING)
    with pytest.raises(EngineTransitionError):
        service.transition(engine["engine_id"], EngineState.STARTING)

    service.transition(engine["engine_id"], EngineState.PAUSED)
    service.transition(engine["engine_id"], EngineState.RUNNING)
    service.transition(engine["engine_id"], EngineState.STOPPING)
    stopped = service.transition(engine["engine_id"], EngineState.STOPPED)
    assert stopped["state"] == EngineState.STOPPED


def test_claim_refuses_an_engine_owned_by_another_live_process(clean_db):
    engine = _engine(AccountService())
    mine = EngineService(owner="host-a:1")
    other = EngineService(owner="host-b:2")

    mine.claim(engine["engine_id"])
    mine.transition(engine["engine_id"], EngineState.STARTING)

    with pytest.raises(EngineTransitionError) as excinfo:
        other.claim(engine["engine_id"])
    assert excinfo.value.code == "ENGINE_OWNED_ELSEWHERE"


def test_claim_recovers_a_stopped_record(clean_db):
    engine = _engine(AccountService())
    record = EngineService(owner="host-a:1").claim(engine["engine_id"])
    assert record["owner"] == "host-a:1"


def test_recovery_closes_records_left_by_another_process(clean_db):
    engine = _engine(AccountService())
    old = EngineService(owner="host-old:9")
    old.claim(engine["engine_id"])
    old.transition(engine["engine_id"], EngineState.STARTING)
    old.transition(engine["engine_id"], EngineState.RUNNING)

    recovered = EngineService(owner="host-new:10").recover()

    assert engine["engine_id"] in recovered
    record = EngineService().get(engine["engine_id"])
    assert record["state"] == EngineState.STOPPED
    assert record["desired_state"] == "STOPPED"
    assert record["owner"] == ""
    assert "process restart" in record["last_error"]


def test_recovery_does_not_touch_this_process(clean_db):
    engine = _engine(AccountService())
    me = EngineService(owner="host-me:1")
    me.claim(engine["engine_id"])
    me.transition(engine["engine_id"], EngineState.STARTING)
    me.transition(engine["engine_id"], EngineState.RUNNING)

    assert me.recover(owner="host-me:1") == []
    assert EngineService().get(engine["engine_id"])["state"] == EngineState.RUNNING


def test_heartbeat_counters_peak_and_reconcile_are_recorded(clean_db):
    engine = _engine(AccountService())
    service = EngineService()

    service.heartbeat(engine["engine_id"], tick=True, market_data=True)
    service.bump_orders(engine["engine_id"], submitted=2, rejected=1)
    peak = service.record_peak(engine["engine_id"], 1050.0)
    service.record_reconcile(engine["engine_id"], "reconciled: 0 positions")

    record = service.get(engine["engine_id"])
    assert record["ticks"] == 1
    assert record["last_market_data_at"]
    assert record["orders_submitted"] == 2
    assert record["orders_rejected"] == 1
    assert record["peak_equity"] == 1050.0
    assert peak == 1050.0
    assert record["reconcile_status"].startswith("reconciled")
    assert record["reconciled_at"]

    # A lower equity never lowers the high-water mark.
    assert service.record_peak(engine["engine_id"], 900.0) == 1050.0


def test_unknown_engine_is_reported(clean_db):
    with pytest.raises(EngineStateError):
        EngineService().get("missing")


def test_release_clears_the_owner_and_stops(clean_db):
    engine = _engine(AccountService())
    service = EngineService(owner="host-a:1")
    service.claim(engine["engine_id"])
    service.release(engine["engine_id"])

    record = EngineService().get(engine["engine_id"])
    assert record["owner"] == ""
    assert record["state"] == EngineState.STOPPED
    assert record["desired_state"] == "STOPPED"
