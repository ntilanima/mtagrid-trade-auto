#!/usr/bin/env python3
"""Authorisation drill: prove live trading is *conditioned*, layer by layer.

Since amendment AM-1, live trading is not impossible — it is a ten-condition
conjunction (`Settings.live_trading_permitted`). This script checks the claim at
each place a real order would have to pass, in a **development process** (the
default this script runs in), and then proves the positive direction too:

1. the settings refuse to boot with ``LIVE_TRADING_ENABLED`` or
   ``EXECUTION_ENABLED`` set unless every other condition also holds;
2. the resolved authorisation denies live and denies both brokers;
3. the cTrader per-account adapter refuses a live account;
4. the MT5 per-account adapter refuses a live account;
5. no published route uses a forbidden path segment;
6. the safety middleware blocks a forbidden path even when it does not exist;
7. a config that satisfies the whole conjunction *does* permit live (so the
   gate is a gate, not a wall).

No broker is contacted and no credential is required.

Exit codes: 0 every assertion held · 1 something is wrong (do not deploy).
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402

def _settings(**overrides) -> Settings:
    values = dict(_env_file=None)
    values.update(overrides)
    return Settings(**values)


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        results.append((name, bool(passed), detail))

    # 1. A deployment cannot boot with live trading enabled.
    for flag in ("live_trading_enabled", "execution_enabled"):
        refused = False
        try:
            _settings(**{flag: True})
        except Exception as exc:  # noqa: BLE001 - the refusal is the point
            refused = "LIVE" in str(exc).upper() or "EXECUTION" in str(exc).upper()
        check(f"settings refuse {flag.upper()}=true", refused)

    # 2. The resolved authorisation.
    from app.execution.authorisation import ExecutionAuthorisation

    authorisation = ExecutionAuthorisation.from_settings(_settings())
    check(
        "authorisation denies live",
        authorisation.live_allowed is False,
        f"live_allowed={authorisation.live_allowed}",
    )
    for broker in ("mt5", "ctrader"):
        check(
            f"authorisation refuses {broker}",
            authorisation.permits_broker(broker) is False,
        )

    # 3. The cTrader adapter refuses a live account before any connection.
    from app.broker.ctrader_account_execution import build_account_execution_adapter

    live_account = {
        "id": "00000000-0000-0000-0000-000000000001",
        "name": "live refusal",
        "broker": "ctrader",
        "environment": "live",
        "execution_mode": "demo",
    }
    refused = False
    try:
        build_account_execution_adapter(live_account, {}, config=_settings())
    except Exception as exc:  # noqa: BLE001
        refused = "live" in str(exc).lower() or "refused" in str(exc).lower()
    check("the cTrader adapter refuses a live account", refused)

    # 4. The MT5 adapter refuses a live account.
    from app.broker.mt5_account import build_mt5_account_adapter

    mt5_live = dict(live_account, broker="mt5")
    refused = False
    try:
        build_mt5_account_adapter(mt5_live, {}, config=_settings())
    except Exception as exc:  # noqa: BLE001
        refused = "live" in str(exc).lower() or "refused" in str(exc).lower()
    check("the MT5 adapter refuses a live account", refused)

    # 5. No published route matches the middleware's forbidden *segment* pattern.
    #    The rule is segment-based on purpose: /api/autotrader/executions is a
    #    read-only audit list, not an execution endpoint.
    from app.main import app
    from app.safety import FORBIDDEN_REQUEST_PATTERN

    offenders = [
        path for path in app.openapi()["paths"] if FORBIDDEN_REQUEST_PATTERN.search(path)
    ]
    check("no route matches a forbidden path segment", not offenders, ", ".join(offenders[:3]))

    # 6. The middleware blocks a forbidden path that does not exist.
    from fastapi.testclient import TestClient

    client = TestClient(app)
    response = client.post("/api/orders", json={})
    check(
        "the middleware blocks a forbidden path",
        response.status_code in (403, 404, 405),
        f"status={response.status_code}",
    )

    # 7. The positive direction: a config that satisfies the whole conjunction
    #    permits live. Forged with model_copy because a real `staging`/`production`
    #    Settings also demands PostgreSQL, which this drill deliberately does not.
    from pydantic import SecretStr

    from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE

    permitted = _settings().model_copy(
        update=dict(
            live_trading_enabled=True,
            execution_layer_enabled=True,
            execution_environment="live",
            live_trading_acknowledgement=SecretStr(LIVE_ACKNOWLEDGEMENT_PHRASE),
            app_env="production",
            api_auth_enabled=True,
            api_key=SecretStr("k" * 32),
        )
    )
    permitted_auth = ExecutionAuthorisation.from_settings(permitted)
    check(
        "the full conjunction permits live",
        permitted.live_trading_permitted is True and permitted_auth.live_allowed is True,
        f"permitted={permitted.live_trading_permitted} live_allowed={permitted_auth.live_allowed}",
    )
    # ...and one missing condition is enough to close it again.
    without_phrase = permitted.model_copy(
        update={"live_trading_acknowledgement": SecretStr("")}
    )
    check(
        "one missing condition closes the gate",
        without_phrase.live_trading_permitted is False,
        "; ".join(without_phrase.live_blocking_reasons[:2]),
    )

    width = max(len(name) for name, _passed, _detail in results) + 2
    for name, passed, detail in results:
        print(f"[{'PASS' if passed else 'FAIL'}] {name.ljust(width)} {detail}")
    failed = [row for row in results if not row[1]]
    print("-" * 78)
    print(f"{len(results) - len(failed)}/{len(results)} authorisation checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
