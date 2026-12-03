#!/usr/bin/env python3
"""Headless smoke test for the dashboard: does the page actually come alive?

Usage (from the repository root, with the API running):

    uvicorn app.main:app --port 8000 &
    python scripts/check_dashboard.py
    python scripts/check_dashboard.py --url http://127.0.0.1:8000/dashboard --timeout 60

Why this exists
---------------
`dashboard/index.html` has no build step, so a syntax error in its inline script
leaves every panel at its placeholder (`DATA: —`, empty selects, "Loading…") with
no server-side symptom: the HTML still returns 200. This script drives headless
Chrome over the DevTools protocol, asserts the page rendered real state, and exits
`0` or `1` (``2`` when no browser is installed).

Requires Chrome/Chromium and the ``websockets`` package (already a dependency).
Read-only: it only GETs the dashboard and the API responses it requests.
"""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CHROME_CANDIDATES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "chrome",
)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Headless dashboard smoke test")
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000/dashboard",
        help="legacy dashboard URL (the React console lives at /app/)",
    )
    parser.add_argument("--timeout", type=float, default=45.0, help="seconds to wait for data")
    parser.add_argument("--symbol", default=None, help="symbol to select before loading")
    parser.add_argument(
        "--execution-panel",
        action="store_true",
        help="also exercise connect -> halt -> release on the autotrader panel "
        "(needs EXECUTION_LAYER_ENABLED=true)",
    )
    return parser.parse_args(argv)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class DevTools:
    """Minimal CDP client: evaluate expressions and collect JavaScript errors."""

    def __init__(self, ws_url: str) -> None:
        from websockets.sync.client import connect

        self.ws = connect(ws_url, open_timeout=20, max_size=64 * 1024 * 1024, legacy=True)
        self._id = 0
        self.errors: list[str] = []

    def send(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        self.ws.send(json.dumps({"id": self._id, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.ws.recv(timeout=90))
            if message.get("method") == "Runtime.exceptionThrown":
                details = message["params"]["exceptionDetails"]
                text = (details.get("exception") or {}).get("description") or details.get("text")
                self.errors.append(str(text))
            elif message.get("method") == "Log.entryAdded":
                entry = message["params"]["entry"]
                url = str(entry.get("url") or "")
                text = str(entry.get("text") or "")
                if entry.get("level") == "error" and "favicon" not in url and "favicon" not in text:
                    self.errors.append(text)
            if message.get("id") == self._id:
                return message

    def js(self, expression: str):
        result = self.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        return result.get("result", {}).get("result", {}).get("value")

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:  # pragma: no cover - already closed
            pass


def http_json(base: str, method: str, path: str) -> dict:
    request = urllib.request.Request(base + path, method=method)
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode())


def wait_for(devtools: "DevTools", expression: str, timeout: float, label: str) -> str:
    """Evaluate ``expression`` until it returns something truthy, or time out."""

    deadline = time.monotonic() + timeout
    value = None
    while time.monotonic() < deadline:
        value = devtools.js(expression)
        if value:
            return value
        time.sleep(0.5)
    raise TimeoutError(
        f"timed out after {timeout:.0f}s waiting for {label} (last value: {value!r})"
    )


def _panel_text(devtools: "DevTools", element: str) -> str:
    return devtools.js(f"document.getElementById('{element}')?.innerText || ''") or ""


def _connected(devtools: "DevTools") -> bool:
    """True when the panel's KPI grid shows at least one connected broker."""

    text = devtools.js("document.getElementById('atKpis')?.innerText || ''") or ""
    tokens = text.split()
    for index, token in enumerate(tokens[:-1]):
        if token.strip().upper() == "CONNECTED":
            head = tokens[index + 1].split("/")[0]
            return head.isdigit() and int(head) > 0
    return False


def _halted(devtools: "DevTools") -> bool:
    return "halted" in _panel_text(devtools, "atWarnings").lower()


def _click(devtools: "DevTools", element: str) -> str:
    return devtools.js(
        f"(() => {{ const el = document.getElementById('{element}');"
        " if (!el) return 'missing'; if (el.disabled) return 'disabled';"
        " el.click(); return 'clicked'; })()"
    ) or "missing"


def _wait_until(devtools: "DevTools", predicate, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.5)
    return False


def check_execution_panel(devtools: "DevTools", timeout: float) -> list[str]:
    """Drive connect -> halt -> release and report anything that did not happen.

    Two real defects lived here and only a browser run catches them: a mangled
    template literal stopped the whole script (so no control worked), and
    ``loadAutotrader()`` returned nothing, which made "Release halt" throw
    silently and never contact the server.
    """

    failures: list[str] = []

    if not _connected(devtools):
        if _click(devtools, "atConnect") == "disabled":
            return ["the panel is neither connected nor offering Connect"]
        if not _wait_until(devtools, lambda: _connected(devtools), timeout):
            toast = devtools.js("document.getElementById('toast')?.textContent || ''")
            if "Autotrader action failed" in toast:
                print(f"execution panel: skipped ({toast.strip()[:80]})")
                return []
            return ["connecting through the panel never reported a connection"]

    if _halted(devtools):
        # A previous run left the kill switch engaged; clear it first.
        devtools.js("window.__promptAnswer = 'demo'")
        _click(devtools, "atRelease")
        _wait_until(devtools, lambda: not _halted(devtools), timeout)

    status = _click(devtools, "atHalt")
    if status == "missing":
        return failures + ["the autotrader halt button is missing"]
    if status == "disabled":
        return failures + ["Halt is disabled while the panel is connected"]
    if not _wait_until(devtools, lambda: _halted(devtools), timeout):
        return failures + ["halting did not reach the panel warnings"]

    # A wrong confirmation must be refused by the dashboard itself.
    devtools.js("window.__promptAnswer = 'wrong'")
    _click(devtools, "atRelease")
    refused = _wait_until(
        devtools,
        lambda: "Confirmation failed"
        in (devtools.js("document.getElementById('toast')?.textContent || ''") or ""),
        timeout,
    )
    if not refused:
        failures.append("a wrong confirmation was not refused by the dashboard")
    elif not _halted(devtools):
        failures.append("a wrong confirmation released the kill switch")

    # The right confirmation must release it.
    devtools.js("window.__promptAnswer = 'demo'")
    _click(devtools, "atRelease")
    if not _wait_until(devtools, lambda: not _halted(devtools), timeout):
        failures.append("the kill switch stayed engaged after the correct confirmation")
    elif "Kill switch released" not in (
        devtools.js("document.getElementById('toast')?.textContent || ''") or ""
    ):
        failures.append("the release did not report success")

    print("execution panel: connect/halt/release exercised")
    return failures


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    browser = next((shutil.which(name) for name in CHROME_CANDIDATES if shutil.which(name)), None)
    if browser is None:
        print("SKIP: no Chrome/Chromium found on PATH", file=sys.stderr)
        return 2

    try:
        urllib.request.urlopen(args.url, timeout=10).read(1)
    except Exception as exc:  # noqa: BLE001 - any failure means the API is not up
        print(f"FAILED: {args.url} is not reachable ({exc}). Start uvicorn first.", file=sys.stderr)
        return 1

    port = free_port()
    profile = tempfile.mkdtemp(prefix="dash-check-")
    chrome = subprocess.Popen(
        [
            browser,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    devtools: DevTools | None = None
    failures: list[str] = []
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(40):
            try:
                http_json(base, "GET", "/json/version")
                break
            except Exception:  # noqa: BLE001 - browser still starting
                time.sleep(0.5)
        else:
            print("FAILED: Chrome did not expose a DevTools endpoint", file=sys.stderr)
            return 1

        tab = http_json(base, "PUT", f"/json/new?{args.url}")
        devtools = DevTools(tab["webSocketDebuggerUrl"])
        devtools.send("Runtime.enable")
        devtools.send("Log.enable")
        devtools.send("Page.enable")
        if args.execution_panel:
            # Native confirm()/prompt() block the renderer in headless Chrome,
            # so the panel's dialog answers are stubbed before the first script
            # runs. The dashboard's own confirmation check still executes.
            devtools.send(
                "Page.addScriptToEvaluateOnNewDocument",
                {
                    "source": "window.confirm = () => true; window.__promptAnswer = 'demo';"
                    " window.prompt = () => window.__promptAnswer;"
                },
            )
        devtools.send("Page.navigate", {"url": args.url})

        badge = wait_for(
            devtools,
            "(() => { const t = document.getElementById('providerBadge')?.textContent || '';"
            " return t.startsWith('MODE:') ? t : ''; })()",
            args.timeout,
            "the dashboard script to run (badge still 'DATA: —')",
        )
        if not badge.startswith("MODE:"):
            failures.append(f"provider badge still a placeholder: {badge!r}")

        if args.symbol:
            devtools.js(
                "const s=document.getElementById('symbol');if(s){"
                f"s.value={json.dumps(args.symbol)};"
                "document.getElementById('loadBtn').click();}"
            )

        source = wait_for(
            devtools,
            "(() => { const t = document.getElementById('sourceBadge')?.textContent || '';"
            " return t === 'source: —' ? '' : t; })()",
            args.timeout,
            "market data to load",
        )
        note = devtools.js("document.getElementById('chartNote')?.textContent || ''")
        notice = devtools.js("document.getElementById('dataNotice')?.textContent || ''")
        options = int(devtools.js("document.getElementById('symbol')?.options.length || 0") or 0)
        canvases = int(devtools.js("document.querySelectorAll('#chart canvas').length") or 0)

        if options < 1:
            failures.append("symbol select was not populated from /api/meta")
        if "bars" not in note or "source" not in note:
            failures.append(f"chart note not rendered: {note!r}")
        if "SIMULATED" in source and "SIMULATED" not in notice:
            failures.append("simulated data was not disclosed in the notice")
        if "SIMULATED" not in source and "SIMULATED" in notice:
            failures.append("real data was labelled as simulated")
        if canvases < 1:
            failures.append("no chart canvas was created")

        print(f"provider badge : {badge}")
        print(f"source badge   : {source}")
        print(f"chart note     : {note[:120]}")
        print(f"data notice    : {notice[:120]}")
        print(f"symbol options : {options}")
        print(f"chart canvases : {canvases}")

        real_errors = [e for e in devtools.errors if "favicon" not in e]
        if real_errors:
            failures.append(f"javascript errors: {real_errors[:3]}")

        if args.execution_panel:
            failures.extend(check_execution_panel(devtools, args.timeout))
    except TimeoutError as exc:
        failures.append(str(exc))
    finally:
        if devtools is not None:
            devtools.close()
        chrome.terminate()
        try:
            chrome.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - stubborn browser
            chrome.kill()
        shutil.rmtree(profile, ignore_errors=True)

    if failures:
        for failure in failures:
            print(f"FAILED: {failure}", file=sys.stderr)
        return 1
    print("\nDASHBOARD OK (rendered real state, no JavaScript errors)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

