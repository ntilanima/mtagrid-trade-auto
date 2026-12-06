"""The remote-gateway probe: reachable, authenticated, and honest.

The bridge is started on a real loopback socket using the **real** app, so these
tests exercise HTTP and the bearer-token dependency rather than a mock. No
terminal is involved: ``/livez``, ``/health`` and ``/accounts`` answer without one
— the host reports ``terminal_unavailable`` honestly, and the probe surfaces that
instead of pretending otherwise.
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parent.parent
for entry in (ROOT / "bridge", ROOT / "scripts"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from mt5_bridge.app import create_app  # noqa: E402
from mt5_bridge.settings import BridgeSettings  # noqa: E402
from verify_mt5_gateway import probe  # noqa: E402

TOKEN = "v" * 32


def bridge_settings(**overrides) -> BridgeSettings:
    values = dict(
        _env_file=None,
        mt5_bridge_token=TOKEN,
        mt5_bridge_symbols="EURUSD,GBPUSD",
        mt5_bridge_max_sessions=2,
        mt5_bridge_idle_ttl_seconds=60,
    )
    values.update(overrides)
    return BridgeSettings(**values)


def serve(app: FastAPI) -> tuple[uvicorn.Server, int]:
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="error", lifespan="off"
    )
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started, "the test bridge did not start"
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, port


@pytest.fixture()
def bridge():
    server, port = serve(create_app(bridge_settings()))
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True


def checks(report: dict) -> dict[str, dict]:
    return {row["check"]: row for row in report["checks"]}


def test_a_healthy_gateway_passes_every_required_check(bridge):
    report = probe(bridge, TOKEN)

    assert report["ok"] is True, report
    assert report["code"] is None
    names = checks(report)
    assert names["livez"]["ok"] is True
    # The one check a misconfigured cloud bridge fails: it must not answer
    # unauthenticated callers.
    assert names["auth_required"]["ok"] is True
    assert names["health"]["ok"] is True
    assert names["sessions"]["ok"] is True
    assert report["health"]["bridge"] == "ok"
    assert report["health"]["terminal_available"] is False
    assert report["health"]["state"] == "terminal_unavailable"
    assert report["sessions"]["max_sessions"] == 2


def test_the_wrong_token_is_reported_as_unauthorised_not_as_a_bridge_failure(bridge):
    report = probe(bridge, "w" * 32)

    assert report["ok"] is False
    assert report["code"] == "UNAUTHORIZED"
    names = checks(report)
    assert names["livez"]["ok"] is True
    assert names["auth_required"]["ok"] is True
    assert names["health"]["ok"] is False


def test_a_terminal_is_only_required_when_asked(bridge):
    assert probe(bridge, TOKEN)["ok"] is True

    report = probe(bridge, TOKEN, require_terminal=True)

    assert report["ok"] is False
    assert report["code"] == "TERMINAL_UNAVAILABLE"
    assert checks(report)["terminal"]["ok"] is False


def test_plain_http_is_refused_when_tls_is_required(bridge):
    report = probe(bridge, TOKEN, expect_tls=True)

    assert report["ok"] is False
    assert report["code"] == "TLS_REQUIRED"


def test_plain_http_on_loopback_is_advisory_only(bridge):
    transport = checks(probe(bridge, TOKEN))["transport"]

    assert transport["required"] is False
    assert transport["ok"] is True


def test_an_unconfigured_deployment_sends_no_request():
    for base, token in (("", ""), ("http://127.0.0.1:1", ""), ("", TOKEN)):
        report = probe(base, token)
        assert report["ok"] is False
        assert report["code"] == "MT5_GATEWAY_NOT_CONFIGURED"
        assert checks(report)["configured"]["ok"] is False


def test_an_unreachable_bridge_is_reported_without_raising():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    report = probe(f"http://127.0.0.1:{port}", TOKEN, timeout=1.0)

    assert report["ok"] is False
    assert report["code"] == "MT5_GATEWAY_UNREACHABLE"


def test_a_bridge_with_no_token_check_is_caught():
    """The failure a cloud deployment must never have: an open order surface."""

    open_app = FastAPI()

    @open_app.get("/livez")
    def livez() -> dict:
        return {"ok": True, "service": "mt5-bridge", "version": "0.0.0"}

    @open_app.get("/health")
    def health() -> dict:
        return {"bridge": "ok", "terminal_available": True, "symbols": ["EURUSD"]}

    server, port = serve(open_app)
    try:
        report = probe(f"http://127.0.0.1:{port}", TOKEN)
    finally:
        server.should_exit = True

    assert report["ok"] is False
    assert report["code"] == "BRIDGE_UNAUTHENTICATED"
    assert checks(report)["auth_required"]["ok"] is False


def test_the_report_never_contains_the_token(bridge):
    report = probe(bridge, TOKEN)

    payload = json.dumps(report)
    assert TOKEN not in payload
    assert "Authorization" not in payload
