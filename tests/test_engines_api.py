"""Engine control API: mapping, refusals and the route-naming rule."""

from __future__ import annotations

import pytest

from app.accounts import AccountService
from app.engines.supervisor import SupervisorError


class FakeSupervisor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.raise_on: dict[str, Exception] = {}
        #: Per-engine failures, so a bulk call can be half-accepted.
        self.raise_for: dict[str, Exception] = {}
        self.engines: list[dict] = []

    def _record(self, action: str, engine_id: str, **payload):
        self.calls.append((action, engine_id, payload))
        error = self.raise_for.get(engine_id) or self.raise_on.get(action)
        if error is not None:
            raise error
        return {"engine_id": engine_id, "state": "RUNNING", "action": action}

    def live(self, engine_id: str) -> bool:
        return False

    def status(self):
        return {
            "engines": self.engines,
            "running": 0,
            "errors": 0,
            "stale": 0,
            "owner": "test:1",
        }

    def start_engine(self, engine_id):
        return self._record("start", engine_id)

    def pause_engine(self, engine_id, *, reason="operator"):
        return self._record("pause", engine_id, reason=reason)

    def resume_engine(self, engine_id):
        return self._record("resume", engine_id)

    def stop_engine(self, engine_id, *, reason="operator"):
        return self._record("stop", engine_id, reason=reason)

    def restart_engine(self, engine_id):
        return self._record("restart", engine_id)

    def reconcile_engine(self, engine_id):
        return self._record("reconcile", engine_id)

    def emergency_stop(self, reason="operator emergency stop"):
        self.calls.append(("emergency_stop", "", {"reason": reason}))
        return {"halted": True, "stopped": [], "reason": reason}


@pytest.fixture()
def fake_supervisor(monkeypatch):
    fake = FakeSupervisor()
    monkeypatch.setattr("app.api.routes_engines.supervisor", fake)
    return fake


def _engine(name="API engine", mode="paper") -> dict:
    accounts = AccountService()
    account = accounts.create_account(
        {"name": name, "broker": "ctrader", "environment": "demo", "execution_mode": mode}
    )
    return accounts.register_engine(account["id"])


def test_the_engine_list_is_the_supervisor_view(client, fake_supervisor):
    body = client.get("/api/engines").json()
    assert body["owner"] == "test:1"
    assert body["engines"] == []


def test_an_ungregistered_account_has_no_engine(client, fake_supervisor):
    response = client.get("/api/engines/accounts/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "ENGINE_NOT_REGISTERED"


def test_the_account_route_finds_its_engine(client, fake_supervisor):
    engine = _engine()
    response = client.get(f"/api/engines/accounts/{engine['account_id']}")
    assert response.status_code == 200
    assert response.json()["engine_id"] == engine["engine_id"]


def test_unknown_engine_ids_are_not_found(client, fake_supervisor):
    assert client.get("/api/engines/nope").status_code == 404


@pytest.mark.parametrize("action", ["start", "pause", "resume", "stop", "restart", "reconcile"])
def test_each_control_calls_the_supervisor(client, fake_supervisor, action):
    engine = _engine()
    response = client.post(f"/api/engines/{engine['engine_id']}/{action}")
    assert response.status_code == 200
    assert response.json()["action"] == action
    assert fake_supervisor.calls[0][:2] == (action, engine["engine_id"])


def test_a_supervisor_refusal_is_a_409_with_a_code(client, fake_supervisor):
    engine = _engine()
    fake_supervisor.raise_on["start"] = SupervisorError(
        "already running", code="ENGINE_ALREADY_RUNNING"
    )
    response = client.post(f"/api/engines/{engine['engine_id']}/start")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ENGINE_ALREADY_RUNNING"


def test_emergency_stop_passes_the_reason(client, fake_supervisor):
    response = client.post("/api/engines/emergency-stop", json={"reason": "drill"})
    assert response.status_code == 200
    assert response.json()["halted"] is True
    assert fake_supervisor.calls[-1][2]["reason"] == "drill"


def test_engine_routes_never_use_a_forbidden_segment(client):
    forbidden = ("orders", "execute", "execution", "live", "funding")
    document = client.get("/openapi.json").json()
    engine_paths = [path for path in document["paths"] if path.startswith("/api/engines")]
    assert engine_paths, "the engine routes should be in the document"
    for path in engine_paths:
        lowered = path.lower()
        assert not any(token in lowered for token in forbidden), path


# --- bulk control (the fleet surface) ---------------------------------------


def _fake_engine(account_id: str, name: str | None = None) -> dict:
    return {
        "engine_id": f"eng-{account_id}",
        "account_id": account_id,
        "account": {"name": name or f"Account {account_id}"},
        "state": "STOPPED",
    }


def test_bulk_control_attempts_every_registered_engine(client, fake_supervisor):
    fake_supervisor.engines = [_fake_engine("a"), _fake_engine("b")]

    response = client.post("/api/engines/bulk", json={"action": "start"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["requested"] == 2
    assert [row["engine_id"] for row in body["accepted"]] == ["eng-a", "eng-b"]
    assert body["refused"] == []
    assert [call[:2] for call in fake_supervisor.calls] == [
        ("start", "eng-a"),
        ("start", "eng-b"),
    ]


def test_one_refusal_does_not_stop_the_other_engines(client, fake_supervisor):
    fake_supervisor.engines = [_fake_engine("a"), _fake_engine("b")]
    fake_supervisor.raise_for["eng-a"] = SupervisorError(
        "the account's execution mode is disabled", code="ENGINE_DISABLED"
    )

    body = client.post("/api/engines/bulk", json={"action": "start"}).json()

    assert [row["engine_id"] for row in body["accepted"]] == ["eng-b"]
    assert body["refused"] == [
        {
            "engine_id": "eng-a",
            "account": "Account a",
            "code": "ENGINE_DISABLED",
            "message": "the account's execution mode is disabled",
        }
    ]


def test_bulk_control_can_be_narrowed_to_chosen_accounts(client, fake_supervisor):
    fake_supervisor.engines = [_fake_engine("a"), _fake_engine("b")]

    body = client.post(
        "/api/engines/bulk", json={"action": "start", "account_ids": ["b"]}
    ).json()

    assert body["requested"] == 1
    assert body["scope"] == ["b"]
    assert fake_supervisor.calls[0][:2] == ("start", "eng-b")


def test_bulk_stop_carries_the_operator_reason(client, fake_supervisor):
    fake_supervisor.engines = [_fake_engine("a")]

    client.post("/api/engines/bulk", json={"action": "stop", "reason": "close of day"})

    assert fake_supervisor.calls[-1][2]["reason"] == "close of day"


def test_an_unknown_bulk_action_is_refused_before_anything_runs(client, fake_supervisor):
    fake_supervisor.engines = [_fake_engine("a")]

    response = client.post("/api/engines/bulk", json={"action": "liquidate"})

    assert response.status_code == 422
    assert fake_supervisor.calls == []


def test_bulk_control_never_invents_engines(client, fake_supervisor):
    body = client.post("/api/engines/bulk", json={"action": "start"}).json()

    assert body["requested"] == 0
    assert body["accepted"] == []
    assert body["refused"] == []
    assert fake_supervisor.calls == []
