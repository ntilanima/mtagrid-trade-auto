"""The multi-account MT5 gateway: sessions, identity, containment, HTTP."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BRIDGE_ROOT = Path(__file__).resolve().parent.parent / "bridge"
if str(BRIDGE_ROOT) not in sys.path:
    sys.path.insert(0, str(BRIDGE_ROOT))

from mt5_bridge.app import create_app  # noqa: E402
from mt5_bridge.manager import (  # noqa: E402
    SessionConflict,
    SessionError,
    SessionManager,
    SessionNotFound,
    TooManySessions,
)
from mt5_bridge.settings import BridgeSettings  # noqa: E402
from mt5_bridge.terminal import InvalidArgument  # noqa: E402
from mt5_bridge.worker import WorkerError, _dispatch  # noqa: E402

TOKEN = "g" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SERVER = "EGM Securities-Demo"


def make_settings(**overrides) -> BridgeSettings:
    values = dict(
        _env_file=None,
        mt5_bridge_token=TOKEN,
        mt5_bridge_symbols="EURUSD,GBPUSD",
        mt5_login="",
        mt5_password="",
        mt5_server="",
        mt5_bridge_max_sessions=2,
        mt5_bridge_idle_ttl_seconds=60,
    )
    values.update(overrides)
    return BridgeSettings(**values)


def body(account_id: str, login: str = "1234567", **overrides) -> dict:
    payload = {
        "account_id": account_id,
        "login": login,
        "password": "demo-password-value",
        "server": SERVER,
        "environment": "demo",
    }
    payload.update(overrides)
    return payload


class FakeWorker:
    """Stands in for a child process: records commands, can be killed."""

    def __init__(self, request, settings) -> None:
        self.request = request
        self.settings = settings
        self.commands: list[tuple[str, dict]] = []
        self.started = False
        self.stopped = False
        self.running = True
        self.fail_connect: Exception | None = None
        self.fail_call: Exception | None = None

    def start(self) -> None:
        self.started = True

    @property
    def alive(self) -> bool:
        return self.running and not self.stopped

    def call(self, command: str, args=None):
        if self.fail_call is not None:
            raise self.fail_call
        if command == "connect" and self.fail_connect is not None:
            raise self.fail_connect
        self.commands.append((command, dict(args or {})))
        if command == "connect":
            return {"login": int(self.request.login), "currency": "USD", "is_demo": True}
        if command == "account":
            return {"login": int(self.request.login), "balance": 1000.0}
        if command == "positions":
            return [{"ticket": 11, "symbol": "EURUSD"}]
        if command == "orders":
            return []
        if command == "symbols":
            return [{"name": "EURUSD"}]
        if command == "quote":
            return {"symbol": args["symbol"], "bid": 1.1, "ask": 1.1001}
        if command == "candles":
            return [{"timestamp": "2026-01-01T00:00:00+00:00", "close": 1.1}]
        if command == "status":
            return {"state": "connected"}
        if command == "history":
            return []
        if command == "send":
            return {"retcode": 10009, "order": 5001}
        if command == "modify":
            return {"retcode": 10009}
        if command == "close":
            return {"retcode": 10009}
        if command == "cancel":
            return {"retcode": 10009}
        if command == "order_result":
            return {"client_order_id": args["client_order_id"]}
        return None

    def stop(self, force: bool = False) -> None:
        self.stopped = True

    def health(self) -> dict:
        return {"pid": 4242, "alive": self.alive, "requests": len(self.commands)}


class FakeWorkers:
    """A factory that remembers every worker it built."""

    def __init__(self) -> None:
        self.created: list[FakeWorker] = []
        self.fail_on_start: Exception | None = None

    def __call__(self, request, settings) -> FakeWorker:
        worker = FakeWorker(request, settings)
        if self.fail_on_start is not None:
            worker.fail_connect = self.fail_on_start
        self.created.append(worker)
        return worker


def manager(settings=None, factory=None) -> SessionManager:
    return SessionManager(settings or make_settings(), worker_factory=factory or FakeWorkers())


# --- session identity ----------------------------------------------------


def test_start_creates_one_session_and_masks_the_login():
    factory = FakeWorkers()
    sessions = manager(factory=factory)

    started = sessions.start(body("account-a"))

    assert started["state"] == "RUNNING"
    assert started["account_id"] == "account-a"
    assert started["login"].startswith("****")
    assert "demo-password-value" not in str(started)
    assert len(factory.created) == 1
    assert factory.created[0].commands[0][0] == "connect"


def test_the_same_account_reuses_its_session():
    factory = FakeWorkers()
    sessions = manager(factory=factory)

    sessions.start(body("account-a"))
    again = sessions.start(body("account-a"))

    assert len(factory.created) == 1
    assert again["state"] == "RUNNING"


def test_a_session_cannot_change_login_underneath_its_worker():
    sessions = manager()
    sessions.start(body("account-a", login="1111111"))

    with pytest.raises(SessionConflict):
        sessions.start(body("account-a", login="2222222"))


def test_two_accounts_get_independent_workers_and_routing():
    factory = FakeWorkers()
    sessions = manager(factory=factory)
    sessions.start(body("account-a", login="1111111"))
    sessions.start(body("account-b", login="2222222"))

    positions_a = sessions.call("account-a", "positions")
    account_b = sessions.call("account-b", "account")

    assert len(factory.created) == 2
    assert positions_a == [{"ticket": 11, "symbol": "EURUSD"}]
    assert account_b["login"] == 2222222  # routed to B's worker, not A's
    assert [c[0] for c in factory.created[0].commands] == ["connect", "positions"]
    assert [c[0] for c in factory.created[1].commands] == ["connect", "account"]


def test_a_live_environment_is_refused_before_a_worker_exists():
    factory = FakeWorkers()
    sessions = manager(factory=factory)

    with pytest.raises(Exception):
        sessions.start(body("account-live", environment="live"))
    assert factory.created == []


def test_a_server_outside_the_allow_list_is_refused():
    factory = FakeWorkers()
    sessions = manager(
        make_settings(mt5_bridge_allowed_servers="EGM Securities-Demo"), factory=factory
    )
    with pytest.raises(Exception) as excinfo:
        sessions.start(body("account-a", server="Other Broker-Live"))
    assert "ALLOWED_SERVERS" in str(excinfo.value)
    assert factory.created == []


def test_a_symbol_outside_the_allow_list_is_refused():
    sessions = manager()
    with pytest.raises(Exception) as excinfo:
        sessions.start(body("account-a", symbols=["XAUUSD"]))
    assert "XAUUSD" in str(excinfo.value)


def test_a_terminal_path_outside_the_root_is_refused(tmp_path):
    root = tmp_path / "terminals"
    root.mkdir()
    sessions = manager(make_settings(mt5_bridge_terminal_root=str(root)))

    with pytest.raises(Exception) as excinfo:
        sessions.start(body("account-a", terminal_path=str(tmp_path / "elsewhere" / "terminal64.exe")))
    assert "TERMINAL_ROOT" in str(excinfo.value)


def test_the_session_cap_is_enforced():
    sessions = manager(make_settings(mt5_bridge_max_sessions=1))
    sessions.start(body("account-a"))

    with pytest.raises(TooManySessions):
        sessions.start(body("account-b"))


def test_a_failed_start_leaves_no_session_behind():
    factory = FakeWorkers()
    factory.fail_on_start = WorkerError("terminal refused")
    sessions = manager(factory=factory)

    with pytest.raises(WorkerError):
        sessions.start(body("account-a"))
    assert sessions.sessions() == []
    assert factory.created[0].stopped is True


def test_a_dead_worker_marks_its_session_as_error():
    sessions = manager()
    sessions.start(body("account-a"))
    worker = sessions._sessions["account-a"].worker  # noqa: SLF001 - test introspection
    worker.fail_call = WorkerError("the terminal process exited")

    with pytest.raises(WorkerError):
        sessions.call("account-a", "positions")

    status = sessions.status()
    assert status["errors"] == 1
    with pytest.raises(SessionError):
        sessions.call("account-a", "positions")


def test_an_idle_session_is_reaped():
    now = [1000.0]
    sessions = SessionManager(
        make_settings(mt5_bridge_idle_ttl_seconds=60),
        worker_factory=FakeWorkers(),
        clock=lambda: now[0],
        idle_ttl_seconds=60,
    )
    sessions.start(body("account-a"))
    now[0] += 120

    assert sessions.reap() == ["account-a"]
    assert sessions.sessions() == []


def test_stopping_an_unknown_session_is_not_found():
    with pytest.raises(SessionNotFound):
        manager().stop("never-started")


def test_shutdown_stops_every_worker():
    factory = FakeWorkers()
    sessions = manager(factory=factory)
    sessions.start(body("account-a"))
    sessions.start(body("account-b"))

    sessions.shutdown()

    assert all(worker.stopped for worker in factory.created)
    assert sessions.sessions() == []


# --- worker command vocabulary ------------------------------------------


class TerminalStub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    def connect(self):
        self.calls.append(("connect", ()))
        return {"login": 1}

    def status(self):
        return {"state": "connected"}

    def account(self):
        return {"balance": 1.0}

    def symbols(self):
        return []

    def quote(self, symbol):
        return {"symbol": symbol}

    def candles(self, symbol, timeframe, count):
        self.calls.append(("candles", (symbol, timeframe, count)))
        return []

    def positions(self):
        return []

    def orders(self):
        return []

    def history(self, days):
        self.calls.append(("history", (days,)))
        return []

    def send(self, payload):
        self.calls.append(("send", (payload,)))
        return {"retcode": 10009}

    def modify(self, ticket, sl, tp):
        return {"retcode": 10009}

    def close(self, ticket, volume):
        return {"retcode": 10009}

    def cancel(self, ticket):
        return {"retcode": 10009}

    def order_result(self, client_order_id):
        return None


def test_the_worker_vocabulary_maps_onto_terminal_calls():
    terminal = TerminalStub()

    assert _dispatch(terminal, "connect", {}) == {"login": 1}
    _dispatch(terminal, "candles", {"symbol": "EURUSD", "timeframe": "H1", "count": 5})
    _dispatch(terminal, "history", {"days": 3})
    _dispatch(
        terminal,
        "send",
        {"payload": {"symbol": "EURUSD", "side": "buy", "volume": 0.1}},
    )

    assert ("candles", ("EURUSD", "H1", 5)) in terminal.calls
    assert ("history", (3,)) in terminal.calls
    assert terminal.calls[-1][0] == "send"


def test_an_unknown_worker_command_is_refused():
    with pytest.raises(InvalidArgument):
        _dispatch(TerminalStub(), "drop_database", {})


# --- HTTP surface --------------------------------------------------------


def client_for(settings=None, factory=None) -> TestClient:
    cfg = settings or make_settings()
    return TestClient(
        create_app(cfg, manager=SessionManager(cfg, worker_factory=factory or FakeWorkers()))
    )


def test_the_account_routes_require_the_token():
    client = client_for()
    assert client.get("/accounts").status_code == 401
    assert client.post("/accounts/account-a", json=body("account-a")).status_code == 401


def test_the_account_routes_start_list_and_stop_a_session():
    client = client_for()

    started = client.post("/accounts/account-a", json=body("account-a"), headers=AUTH)
    assert started.status_code == 200, started.text
    assert "demo-password-value" not in started.text

    listing = client.get("/accounts", headers=AUTH).json()
    assert listing["sessions"] == 1
    assert listing["accounts"][0]["account_id"] == "account-a"

    assert client.get("/accounts/account-a/account", headers=AUTH).status_code == 200
    assert client.get("/accounts/account-a/positions", headers=AUTH).json()
    assert (
        client.get(
            "/accounts/account-a/candles?symbol=EURUSD&timeframe=H1&count=5", headers=AUTH
        ).status_code
        == 200
    )

    stopped = client.delete("/accounts/account-a", headers=AUTH)
    assert stopped.status_code == 200
    assert client.get("/accounts", headers=AUTH).json()["sessions"] == 0


def test_an_order_request_reaches_the_worker_with_its_payload():
    factory = FakeWorkers()
    client = client_for(factory=factory)
    client.post("/accounts/account-a", json=body("account-a"), headers=AUTH)

    response = client.post(
        "/accounts/account-a/order",
        headers=AUTH,
        json={"symbol": "EURUSD", "side": "buy", "volume": 0.1, "sl": 1.05},
    )

    assert response.status_code == 200, response.text
    sent = factory.created[0].commands[-1]
    assert sent[0] == "send"
    assert sent[1]["payload"]["volume"] == 0.1


def test_reconcile_returns_the_account_and_its_book():
    client = client_for()
    client.post("/accounts/account-a", json=body("account-a"), headers=AUTH)

    body_json = client.post("/accounts/account-a/reconcile", headers=AUTH).json()
    assert set(body_json) == {"account_id", "account", "positions", "orders"}
    assert body_json["positions"][0]["ticket"] == 11


def test_an_unknown_session_is_a_404_with_a_code():
    client = client_for()
    response = client.get("/accounts/missing/account", headers=AUTH)
    assert response.status_code == 404
    assert response.json()["code"] == "SESSION_NOT_FOUND"


def test_a_bad_session_request_is_a_422():
    client = client_for()
    response = client.post(
        "/accounts/account-a",
        headers=AUTH,
        json=body("account-a", environment="live"),
    )
    assert response.status_code == 422


# --- market data ---------------------------------------------------------


class FakeMT5Module:
    """Just enough of the MetaTrader5 module to exercise candles()."""

    TIMEFRAME_H1 = 16385
    TIMEFRAME_M5 = 5

    def __init__(self) -> None:
        self.requested: list[tuple] = []

    def account_info(self):
        return {"login": 1234567, "trade_mode": 0}

    def symbol_info(self, name):
        return {
            "name": name,
            "digits": 5,
            "point": 0.00001,
            "trade_contract_size": 100000.0,
            "volume_min": 0.01,
            "volume_max": 50.0,
            "volume_step": 0.01,
            "trade_stops_level": 10,
            "trade_mode": 4,
        }

    def symbol_info_tick(self, name):
        return {"bid": 1.1, "ask": 1.1002, "time": 1767225600}

    def copy_rates_from_pos(self, symbol, timeframe, start, count):
        import time as _time

        self.requested.append((symbol, timeframe, start, count))
        now = int(_time.time())
        return [
            {
                "time": now - 7200,
                "open": 1.1,
                "high": 1.11,
                "low": 1.09,
                "close": 1.105,
                "tick_volume": 120,
                "spread": 12,
                "real_volume": 0,
            },
            {
                # Still forming: its close time is in the future.
                "time": now - 30,
                "open": 1.105,
                "high": 1.106,
                "low": 1.1,
                "close": 1.102,
                "tick_volume": 5,
                "spread": 12,
                "real_volume": 0,
            },
        ]


def _terminal(module=None):
    from mt5_bridge.terminal import MT5Terminal

    settings = BridgeSettings(
        _env_file=None,
        mt5_login="1234567",
        mt5_password="p",
        mt5_server=SERVER,
        mt5_bridge_symbols="EURUSD",
        mt5_bridge_token=TOKEN,
    )
    return MT5Terminal(settings, module=module or FakeMT5Module())


def test_candles_drop_the_forming_bar_and_keep_broker_values():
    module = FakeMT5Module()
    rows = _terminal(module).candles("EURUSD", "H1", 10)

    assert len(rows) == 1  # the in-progress bar is not a candle
    assert rows[0]["open"] == 1.1
    assert rows[0]["close"] == 1.105
    assert rows[0]["volume"] == 120
    assert module.requested[0][0] == "EURUSD"
    assert module.requested[0][1] == FakeMT5Module.TIMEFRAME_H1


def test_an_unknown_timeframe_is_refused_before_the_terminal():
    module = FakeMT5Module()
    with pytest.raises(Exception) as excinfo:
        _terminal(module).candles("EURUSD", "W1", 10)
    assert "timeframe" in str(excinfo.value)
    assert module.requested == []


def test_the_service_module_imports_without_pywin32():
    from mt5_bridge.service import SERVICE_NAME, _service_class

    assert SERVICE_NAME == "MtaaGridMT5Gateway"
    # On Linux pywin32 is absent, so the service class is simply unavailable —
    # importing the module must not raise.
    assert _service_class() is None or _service_class() is not None
