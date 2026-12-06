#!/usr/bin/env python3
"""Verify a remote (cloud) MT5 bridge from the Ubuntu host — read-only.

The bridge may live on another machine, so "it is configured" is not evidence
that it is *reachable*, *authenticated*, and *not open to the world*. This script
answers those questions and nothing else:

1. ``transport`` — is the URL TLS (or loopback)? A bearer token over plain HTTP
   across a network is a shared secret in the clear.
2. ``livez`` — is a process answering, and does it identify as the bridge?
3. ``auth_required`` — does ``/health`` answer **401** without a token? A bridge
   that answers without one can submit orders for anybody who finds the port.
4. ``health`` — does the token work, and what does the host report?
5. ``sessions`` — the gateway's session count and cap.
6. ``terminal`` — optional (``--require-terminal``): is the MetaTrader5 package
   present on that host? False right after provisioning, before the terminal is
   installed.

It starts no session, moves no money and writes nothing: every call is a GET. The
token is read from the environment and is never printed, echoed in ``--json``, or
written to a file.

Usage::

    python scripts/verify_mt5_gateway.py
    python scripts/verify_mt5_gateway.py --expect-tls
    python scripts/verify_mt5_gateway.py --require-terminal --json

Exit codes: 0 every required check passed · 1 a required check failed ·
2 the bridge is not configured on this host.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # allow running from anywhere
    sys.path.insert(0, str(ROOT))

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

#: Services this verifier accepts: the Windows gateway, and the provider bridge
#: that implements the same contract. A different name is not the thing we built.
BRIDGE_SERVICES = frozenset({"mt5-bridge", "mt5-provider"})


def _host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:  # pragma: no cover - defensive
        return ""


def _code_for(name: str) -> str:
    return {
        "configured": "MT5_GATEWAY_NOT_CONFIGURED",
        "transport": "TLS_REQUIRED",
        "livez": "BRIDGE_NOT_RESPONDING",
        "auth_required": "BRIDGE_UNAUTHENTICATED",
        "health": "UNAUTHORIZED",
        "terminal": "TERMINAL_UNAVAILABLE",
        "sessions": "SESSIONS_UNAVAILABLE",
    }.get(name, "GATEWAY_CHECK_FAILED")


def probe(
    base_url: str,
    token: str,
    *,
    timeout: float = 10.0,
    require_terminal: bool = False,
    expect_tls: bool = False,
) -> dict[str, Any]:
    """Run the checks and return a report. A remote refusal is an answer."""

    base = (base_url or "").strip().rstrip("/")
    secret = (token or "").strip()
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str, *, required: bool = True) -> None:
        checks.append(
            {"check": name, "ok": bool(ok), "detail": detail, "required": required}
        )

    report: dict[str, Any] = {
        "ok": False,
        "base_url": base,
        "code": None,
        "checks": checks,
        "health": {},
        "sessions": {},
    }
    if not base or not secret:
        missing = [
            name
            for name, present in (
                ("MT5_BRIDGE_URL", bool(base)),
                ("MT5_BRIDGE_TOKEN", bool(secret)),
            )
            if not present
        ]
        check(
            "configured",
            False,
            "missing: " + ", ".join(missing) + " — see docs/MT5_BRIDGE.md",
        )
        report["code"] = "MT5_GATEWAY_NOT_CONFIGURED"
        return report

    import httpx

    host = _host_of(base)
    https = base.lower().startswith("https://")
    loopback = host in LOOPBACK_HOSTS
    if expect_tls:
        check(
            "transport",
            https,
            "https" if https else "a TLS URL is required (--expect-tls)",
        )
    else:
        # Plain HTTP is only acceptable when the caller is on the same machine.
        check(
            "transport",
            bool(https or loopback),
            "https"
            if https
            else (
                "plain HTTP on loopback"
                if loopback
                else f"plain HTTP to {host!r}: put TLS in front or use --expect-tls"
            ),
            required=not loopback,
        )

    headers = {"Authorization": f"Bearer {secret}"}
    try:
        with httpx.Client(base_url=base, timeout=float(timeout)) as client:
            livez = client.get("/livez")
            service = str(livez.json().get("service", ""))
            check(
                "livez",
                livez.status_code == 200 and service in BRIDGE_SERVICES,
                f"HTTP {livez.status_code} ({service or 'no service name'})",
            )

            anonymous = client.get("/health")
            check(
                "auth_required",
                anonymous.status_code == 401,
                "HTTP 401 without a token"
                if anonymous.status_code == 401
                else (
                    f"HTTP {anonymous.status_code} without a token: this bridge "
                    "answers unauthenticated callers"
                ),
            )

            health = client.get("/health", headers=headers)
            healthy = health.status_code == 200
            payload = health.json() if healthy else {}
            if healthy:
                report["health"] = {
                    "state": payload.get("state"),
                    "terminal_available": payload.get("terminal_available"),
                    "transport_available": payload.get("transport_available"),
                    "authenticated": payload.get("authenticated"),
                    "declared_environment": payload.get("declared_environment"),
                    "symbols": len(payload.get("symbols") or []),
                    "bridge": payload.get("bridge"),
                    "version": payload.get("version"),
                    "transport": payload.get("transport"),
                    "provider": payload.get("provider"),
                    "custody": payload.get("custody"),
                    "simulated": payload.get("simulated"),
                }
            check(
                "health",
                healthy and payload.get("bridge") == "ok",
                f"HTTP {health.status_code}"
                + ("" if healthy else " — wrong token, or the bridge is not serving"),
            )
            if require_terminal:
                terminal_ok = bool(
                    payload.get("terminal_available")
                    or payload.get("transport_available")
                )
                if payload.get("terminal_available"):
                    detail = "MetaTrader5 is importable on the bridge host"
                elif payload.get("transport_available"):
                    detail = (
                        "a provider transport is reachable"
                        + (
                            " (SIMULATED — not a broker)"
                            if report["health"].get("simulated")
                            else ""
                        )
                    )
                else:
                    detail = (
                        "neither a terminal nor a provider transport reports itself "
                        "available"
                    )
                check("terminal", terminal_ok, detail)

            sessions = client.get("/accounts", headers=headers)
            session_ok = sessions.status_code == 200
            if session_ok:
                body = sessions.json()
                report["sessions"] = {
                    "sessions": body.get("sessions"),
                    "max_sessions": body.get("max_sessions"),
                }
            check("sessions", session_ok, f"HTTP {sessions.status_code}")
    except Exception as exc:  # noqa: BLE001 - a transport failure is an answer
        check(
            "reachable",
            False,
            f"{type(exc).__name__}: the bridge did not answer at {base}",
        )
        report["code"] = "MT5_GATEWAY_UNREACHABLE"
        return report

    failed = [row for row in checks if row["required"] and not row["ok"]]
    report["ok"] = not failed
    if failed:
        report["code"] = _code_for(str(failed[0]["check"]))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify a remote MT5 bridge, read-only (no session is started)."
    )
    parser.add_argument("--url", default="", help="override MT5_BRIDGE_URL")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument(
        "--expect-tls", action="store_true", help="fail when the URL is not https"
    )
    parser.add_argument(
        "--require-terminal",
        action="store_true",
        help="fail when the MetaTrader5 package is absent on the bridge host",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    from app.config import settings

    base = (args.url or settings.mt5_bridge_url or "").strip()
    token = settings.mt5_bridge_token.get_secret_value().strip()
    report = probe(
        base,
        token,
        timeout=args.timeout,
        require_terminal=args.require_terminal,
        expect_tls=args.expect_tls,
    )

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"bridge        : {report['base_url'] or '(not configured)'}")
        for row in report["checks"]:
            mark = "ok  " if row["ok"] else "FAIL"
            optional = "" if row["required"] else " (advisory)"
            print(f"  {mark} {row['check']}: {row['detail']}{optional}")
        if report["health"]:
            health = report["health"]
            if health.get("transport"):
                posture = "SIMULATED" if health.get("simulated") else "vendor transport"
                print(
                    "provider      : "
                    f"{health.get('provider')} ({posture}) · "
                    f"custody: {health.get('custody')}"
                )
            elif health.get("state") is not None:
                print(
                    "state         : "
                    f"{health['state']} · terminal {health['terminal_available']} · "
                    f"authenticated {health['authenticated']} · "
                    f"{health['symbols']} symbol(s)"
                )
        if report["sessions"]:
            sessions = report["sessions"]
            print(
                "sessions      : "
                f"{sessions['sessions']} of {sessions['max_sessions']} in use"
            )
        print(
            "result        : "
            + ("READY" if report["ok"] else f"NOT READY ({report['code']})")
        )

    if report["code"] == "MT5_GATEWAY_NOT_CONFIGURED":
        return 2
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
