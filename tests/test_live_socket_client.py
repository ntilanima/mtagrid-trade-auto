"""The live socket client reconnects, resubscribes and stops on auth refusal.

The client is JavaScript, so the behavioural tests live beside it and run under Node's
built-in test runner with a simulated WebSocket. This wrapper keeps them in the normal
suite; it skips loudly when Node is absent rather than pretending a browser-only client
was tested.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
TEST_FILE = FRONTEND / "scripts" / "live.test.mjs"
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_live_socket_client_reconnects_and_refuses_auth():
    result = subprocess.run(
        [NODE, "--test", str(TEST_FILE)],
        cwd=FRONTEND,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "# fail 0" in result.stdout
    assert "# pass 4" in result.stdout
