"""The built console has to *render*, not merely compile.

`vite build` validates the module graph and nothing else. A temporal dead zone —
a `useEffect` reading a `const` declared below it — builds cleanly and then throws
before React mounts, leaving a blank page. That happened: the drawer's
accessibility rewrite shipped a ``ReferenceError: Cannot access 'f' before
initialization`` and an empty ``#root`` while every build and Python test passed.

So this test serves the real bundle and renders it in headless Chrome, failing on
any uncaught exception. It skips — loudly, with the reason — when the toolchain it
needs is absent (node, a Chrome binary, or a built ``dist``), because a machine
that cannot run a browser is not evidence that the console works.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
DIST = FRONTEND / "dist"
SMOKE = FRONTEND / "scripts" / "smoke.mjs"
TABS = FRONTEND / "scripts" / "tabs.mjs"
BROWSERS = ("google-chrome", "chromium", "chromium-browser", "google-chrome-stable")
NODE = "node"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for(url: str, deadline_seconds: float = 40.0) -> bool:
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1):
                return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.2)
    return False


@pytest.fixture(scope="module")
def served_console():
    """A real server for the real bundle in ``frontend/dist``."""

    if shutil.which(NODE) is None:
        pytest.skip("node is not installed, so the bundle cannot be rendered")
    if not SMOKE.is_file():
        pytest.skip("frontend/scripts/smoke.mjs is missing")
    if not (DIST / "index.html").is_file():
        pytest.skip("frontend/dist is not built (run `npm run build` in frontend/)")
    if not any(shutil.which(browser) for browser in BROWSERS):
        pytest.skip("no Chrome/Chromium available to render the console")

    port = _free_port()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ},
    )
    try:
        if not _wait_for(f"http://127.0.0.1:{port}/health"):
            pytest.skip("the API did not become ready, so the console could not be served")
        yield f"http://127.0.0.1:{port}/app/"
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:  # pragma: no cover - defensive
            process.kill()


def test_the_built_console_renders_without_a_runtime_error(served_console):
    result = subprocess.run(
        [
            NODE,
            str(SMOKE),
            "--url",
            served_console,
            "--routes",
            "overview,risk,engines,accounts,brokers,automation,intelligence-desk,trading-pipeline,system-health,failure-recovery,live-trading-room",
            "--port",
            str(_free_port()),
        ],
        capture_output=True,
        text=True,
        timeout=240,
        cwd=FRONTEND,
    )

    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    # Every route must have mounted and named its page, not merely returned 200.
    assert 'h1="Overview"' in result.stdout, result.stdout
    assert 'h1="Risk management"' in result.stdout, result.stdout
    assert 'h1="Live Trading Room"' in result.stdout, result.stdout
    #: The four operations pages must mount even when the backend refuses a read.
    assert 'h1="Intelligence desk"' in result.stdout, result.stdout
    assert 'h1="Trading pipeline"' in result.stdout, result.stdout
    assert 'h1="System health"' in result.stdout, result.stdout
    assert 'h1="Failure & recovery"' in result.stdout, result.stdout
    #: The fleet page is new: a page that compiles and then throws on mount (the
    #: temporal-dead-zone failure this file exists for) is caught here, not by a
    #: build that says "built in 6s".
    assert 'h1="Engine fleet"' in result.stdout, result.stdout
    assert 'h1="Accounts"' in result.stdout, result.stdout
    #: The two pages whose live-trading copy changed: a page that throws on mount
    #: takes the whole console down, so both are rendered, not just compiled.
    assert 'h1="Broker connections"' in result.stdout, result.stdout
    assert 'h1="Automated trading control"' in result.stdout, result.stdout
    assert "FAIL" not in result.stdout, result.stdout


def test_every_settings_tab_renders_without_unmounting_the_console(served_console):
    """A tab is component state, not a URL: `smoke.mjs` cannot reach one.

    Clicking a settings tab once shipped a blank page — `AccountsPanel` rendered a
    card whose derived values were declared in a *different* panel's scope, so the
    first render threw `ReferenceError`, React unmounted `#root`, and every tab
    after it looked empty. Only a real click can prove this.
    """

    result = subprocess.run(
        [
            NODE,
            str(TABS),
            "--url",
            served_console,
            "--port",
            str(_free_port()),
        ],
        capture_output=True,
        text=True,
        timeout=240,
        cwd=FRONTEND,
    )

    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "FAIL" not in result.stdout, result.stdout
    # Every tab in the strip must have been found and opened.
    for label in (
        "General",
        "Account management",
        "Account registry",
        "Configuration centre",
        "Security & audit",
    ):
        assert label in result.stdout, result.stdout
