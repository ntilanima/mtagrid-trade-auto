#!/usr/bin/env python3
"""Deployment preflight: the same report the API serves, printed for a terminal.

Use it as a systemd ``ExecStartPre`` or a container entrypoint gate:

    python scripts/preflight.py            # exit 1 only when a check failed
    python scripts/preflight.py --strict   # exit 1 on warnings too

Exit codes: 0 ready · 1 blocked · 2 strict mode saw a warning.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.deployment.preflight import FAIL, OK, report  # noqa: E402

SYMBOL = {OK: "ok  ", "warn": "warn", FAIL: "FAIL"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check deployment readiness")
    parser.add_argument("--strict", action="store_true", help="treat warnings as blocking")
    parser.add_argument("--json", action="store_true", help="print the raw report")
    args = parser.parse_args(argv)

    payload = report()
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        environment = payload["environment"]
        print(
            f"MtaaGrid Auto {environment['version']} · {environment['app_env']} · "
            f"{environment['trading_mode']} · engines: {environment['engine_runner']}"
        )
        print("-" * 78)
        for check in payload["checks"]:
            print(f"[{SYMBOL.get(check['status'], check['status'])}] {check['name']}")
            print(f"        {check['detail']}")
            if check["hint"]:
                print(f"        → {check['hint']}")
        print("-" * 78)
        counts = payload["counts"]
        print(
            f"{counts['ok']} ok · {counts['warn']} warn · {counts['fail']} fail "
            f"· ready: {'yes' if payload['ready'] else 'NO'}"
        )

    if not payload["ready"]:
        return 1
    if args.strict and payload["counts"]["warn"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
