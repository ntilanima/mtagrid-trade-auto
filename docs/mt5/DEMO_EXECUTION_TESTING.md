# Demo execution testing (MT5)

## 1. The honest position

**No demo order has been sent to MT5.** No EGM terminal has been connected yet, so
there is nothing to execute against. What exists is the execution path, its
guards, and tests that prove the guards — not a filled demo trade.

Two rules follow from that:

* This document never claims an execution succeeded.
* The word "verified" below always means "verified in code or in a test", never
  "verified against a broker".

---

## 2. Where execution is allowed to happen

There is **no HTTP order route**, for either broker. `app/safety.py` refuses any
path containing `orders`/`order`, `execute`, `execution`, `live`, `funding`,
`withdraw`, `deposit` or `transfer`, and `tests/test_mt5_api.py::test_the_connector_exposes_no_order_or_execution_path`
asserts that `/api/mt5/orders`, `/api/mt5/demo/orders`, `/api/mt5/execute` and
`/api/mt5/live` all answer `403 EXECUTION_UNAVAILABLE`.

Execution happens in exactly one place: **a per-account engine** whose account
carries `execution_mode=demo`. That path already enforces, in order:

```
engine tick
  → account still enabled and not halted        (risk/account_state.py)
  → policy checks (daily loss, drawdown, …)     (engines/policies.py)
  → risk gate with broker-fact context          (risk/gate.py)
  → deterministic client_order_id               (execution/account_engine.py)
  → ledger insert, unique (broker, client_order_id)
  → adapter refuse-if-not-demo                  (broker/mt5_account.py)
  → broker
  → broker-reported fill recorded, never assumed (ExecutionRecord)
```

---

## 3. The gates an execution must pass

| Gate | Enforced by | Test |
|---|---|---|
| `TRADING_MODE=paper` | `Settings` validator | `tests/test_config*` |
| `LIVE_TRADING_ENABLED=false` | `Settings` + `safety.validate_safety` | `tests/test_api.py` |
| `MT5_LIVE_TRADING_ENABLED=false` | `Settings` validator refuses to boot if true | `tests/test_mt5_config.py` |
| `MT5_ENVIRONMENT=demo` | `MT5ConnectionManager.require_permitted` | `tests/test_mt5_connection.py` |
| Account is `demo`, verified | `verify_demo_environment`, `MT5AccountAdapter` | `tests/test_mt5_connection.py`, `tests/test_mt5_account_adapter.py` |
| Risk approval | `risk/gate.py` | `tests/test_risk_policies.py` |
| Volume against broker specs | `risk/account_sizing.py` | `tests/test_account_sizing.py` |
| Duplicate order | DB unique `(broker, client_order_id)` | `tests/test_account_engine.py` |
| Kill switch | `execution/control.py` | `scripts/verify_authorisation.py` |

Every one of those is a code path with a test. None of them has been exercised
against a live terminal, which is why the acceptance criteria for this milestone
distinguish "the path exists and is guarded" from "a demo order filled".

---

## 4. The rehearsal you can run today, without a terminal

The simulated backend exists for exactly this and is deterministic:

```bash
.venv/bin/python -m pytest -o addopts='' tests/test_mt5_bridge.py -q     # gateway contract
.venv/bin/python -m pytest -o addopts='' tests/test_account_engine.py -q # submit path
.venv/bin/python scripts/verify_authorisation.py                        # 9 refusals
```

`scripts/verify_authorisation.py` is the important one: it proves that a live
order cannot be constructed from any entry point in this build.

---

## 5. The first real demo order — the order of operations

Do these in order, and do not skip step 2:

1. **Read-only proof.** `python scripts/verify_mt5_account.py --account <uuid>
   --symbol EURUSD` must reach `ALL CHECKS PASSED`. That proves session,
   verification, money, symbols, tick and candles.
2. **Watch one cycle first.** Set the account's `execution_mode` to `demo`, start
   its engine with the API (`POST /api/engines/{id}/start`) **while watching the
   terminal**, and confirm the first tick logs a decision — approved or blocked —
   before any order is expected.
3. **Let one order happen.** A signal must appear on the configured timeframe;
   nothing forces one. If you want to force the path sooner, lower the thresholds
   in *Settings → Strategy configuration*, and record what you changed.
4. **Confirm from the broker, not from us.** The console shows
   `status=submitted` after the API call and only `filled` when the broker
   reports a fill. Compare the ticket in the terminal with
   `GET /api/analytics/performance` and `GET /api/accounts/{id}/snapshot`.
5. **Reconcile.** `POST /api/engines/{id}/reconcile` must agree with the terminal
   with no differences. A difference here is the single most important thing to
   report.

---

## 6. What to record as evidence

For the milestone to claim demo execution, capture:

* the `verify_mt5_account.py` output (read-only),
* the engine's state transitions from `GET /api/engines`,
* the `client_order_id`, broker ticket, requested volume, filled volume and
  broker-reported profit,
* the terminal's own history for the same ticket,
* the reconciliation result.

Until those exist, the correct statement is: **demo execution is implemented and
guarded, and unproven against a broker.**
