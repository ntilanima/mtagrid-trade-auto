# MtaaGrid Auto — Engineering Constitution

This document is the binding contract for every change to this repository. It was
written after the repository audit (see `docs/ARCHITECTURE_AUDIT.md`) because the
project rules require that implementation is checked against a written
constitution. If a change contradicts a rule here, the change is wrong — or this
file is amended first, in the same commit, with the reason.

The product whitepaper (`docs/WHITEPAPER.md`) describes *what* the platform is.
This file describes *what must always remain true*.

---

## Article 1 — Money safety is a backend property

1. No live order may exist unless the deployment environment, the execution
   layer, the environment flag, the exact acknowledgement phrase and the
   per-account authorisation are **all** true at the moment of submission.
2. The frontend is never the enforcement point. A browser control may only
   *request*; the server decides. Any button that appears to authorise
   something the server will refuse must be labelled as a request.
3. `LIVE_TRADING_ENABLED=true` and `EXECUTION_ENABLED=true` remain refused at
   validation (`app/config.py`). Removing those validators is a breaking change
   that needs its own approved milestone — not a side effect of another feature.
4. A restart must never re-arm trading. Kill-switch and daily counters are
   durable (`execution_control`), and live authorisation is per account, stored
   with an actor and a timestamp, never inferred from "it worked last time".
5. Every order is idempotent: `(broker, client_order_id)` is reserved before
   the broker is contacted. Tests must fail if that reservation is bypassed.
6. Simulated money is labelled. A paper fill, a synthetic candle and a
   hypothetical P&L are never presented as broker facts.

## Article 2 — Independence of accounts and engines

1. One trading account has exactly one engine, and an engine has exactly one
   account (`trading_engine_records.account_id` is unique).
2. Engines do not share mutable state. No global "current account", no shared
   position list, no shared risk budget. An exception in one engine must be
   contained by that engine's supervisor.
3. Demo and live are separate identities: separate credentials, separate
   sessions, separate orders, separate utilisation. A demo session may never
   satisfy a live requirement, and vice versa.
4. Adding an account is a data operation (API/UI), never a code change.
5. Account entities carry an owner scope. Cross-scope access returns "not
   found", never a partial payload.

## Article 3 — Configuration is data, not source code

1. Ordinary operational settings (risk limits, strategy parameters, symbols,
   schedules, notification routing, worker intervals) are database-backed and
   editable from the frontend.
2. The `.env` file holds only bootstrap and infrastructure secrets: database
   URL, credential encryption key, initial API key, deployment identity.
3. Safety ceilings stay in the environment. A database compromise must not be
   able to arm execution; therefore no execution-authorising key exists in the
   editable schema (`app/runtime_config/schema.py`).
4. Every write is validated server-side, versioned, attributed to an actor and
   reversible. A rollback writes a new revision; history is never rewritten.
5. Configuration precedence is explicit and reported: global → broker →
   account → engine → strategy. A lower layer overrides a higher one, and the
   API returns *which* layer supplied each effective value.
6. Hot reload is used where safe (strategy, risk, symbols, schedules). Changes
   that need a new connection or process say so ("restart required",
   "reconnect required") instead of pretending they applied.

## Article 4 — Honesty about integrations

1. No fabricated broker capability. If an adapter cannot do something, it
   raises or reports `unsupported`; it never returns a plausible-looking value.
2. Unknown is a state. `None` means "not reported", never `0.0`. This applies
   to commission, swap, margin and equity sources.
3. A connection test is not execution authorisation, and both facts are
   reported separately.
4. MetaTrader 5 does not run natively on Linux. The Windows gateway is a
   separate service; the Linux backend must work without it.
5. Do not claim a broker integration works until it has been exercised against
   a real demo account, and record the evidence in `docs/`.

## Article 5 — Operational durability

1. PostgreSQL is the authoritative store in production; SQLite is a
   development convenience. Every schema change ships as an Alembic migration
   that runs on both.
2. State that decides whether money can move is durable (kill switch, trade
   counters, live authorisation, engine registration).
3. Startup reconciles before it trades: a worker that restarts re-reads broker
   positions and orders instead of assuming its in-memory view.
4. Failures are structured, correlated (`X-Request-ID`) and never swallowed. A
   background loop records its last error and keeps running.
5. Secrets are encrypted at rest, redacted in logs and absent from API
   responses. The encryption key never leaves the environment.

## Article 6 — Change discipline

1. Never delete working functionality without a documented reason in the same
   commit.
2. One milestone per commit series. No unrelated unfinished work mixed in.
3. Every milestone ends with: migrations applied, tests green, docs updated, a
   security review note, and a rollback point.
4. Tests may use mocked brokers; they may never submit a real-money order.
5. A feature is complete when the backend enforces it, the API exposes it, the
   UI can operate it and a test proves it. A screen alone is not a feature.

---

## Enforcement map

| Rule | Enforced in | Proven by |
| --- | --- | --- |
| Live trading locked | `app/config.py`, `app/execution/authorisation.py` | `tests/test_authorisation.py`, `tests/test_safety.py` |
| No order route | `app/api/middleware.py`, `app/safety.py` | `tests/test_api.py` |
| Idempotent orders | `app/execution/state.py`, `app/execution/engine.py` | `tests/test_execution.py` |
| Durable kill switch | `app/execution/control.py` | `tests/test_execution_control.py` |
| Credential encryption | `app/credentials/cipher.py` | `tests/test_credentials.py` |
| Account isolation | `app/accounts/service.py` | `tests/test_accounts.py` |
| Configuration precedence | `app/config_registry/service.py` | `tests/test_config_registry.py` |
| Per-account live authorisation | `app/accounts/service.py` | `tests/test_accounts.py` |
| Migrations on both engines | `migrations/versions/*` | `tests/test_migrations.py`, `scripts/verify_postgres.py` |
| One supervised worker per account | `app/engines/supervisor.py`, `app/engines/service.py` | `tests/test_engine_supervisor.py`, `tests/test_engine_service.py` |
| A restart never re-arms trading | `app/engines/service.py:recover` | `tests/test_engine_service.py` |
| Sizing from broker facts | `app/risk/account_sizing.py` | `tests/test_account_sizing.py` |
| Exposure caps in notional | `app/risk/exposure.py` | `tests/test_exposure.py` |
| Protective policies pause, never flatten | `app/engines/policies.py`, `app/engines/supervisor.py` | `tests/test_risk_policies.py`, `tests/test_engine_supervisor.py` |
| Per-account halt scope | `app/execution/account_engine.py`, `app/risk/account_state.py` | `tests/test_risk_api.py`, `tests/test_account_engine.py` |
| Loss limits measured from the day's opening balance | `app/risk/account_state.py` | `tests/test_account_daily_state.py` |
| A dashboard never opens a broker session | `app/command_centre/service.py`, `app/execution/history.py` | `tests/test_command_centre.py` |
| Unknown profit is never a zero | `app/analytics/ledger.py` | `tests/test_analytics_performance.py` |
| Notifications are outbound-only and never affect trading | `app/observability/notifications.py` | `tests/test_notification_wiring.py` |
| Checking the alert wiring cannot message a chat | `app/api/routes_command_centre.py` | `tests/test_command_centre.py` |
| One engine cannot crash another | `app/engines/runner.py`, `app/engines/process.py` | `tests/test_engine_process_mode.py` |
| A child refuses to trade without operator intent | `app/engines/runner.py` | `tests/test_engine_process_mode.py` |
| Deployment readiness is measured, not claimed | `app/deployment/preflight.py`, `scripts/preflight.py` | `tests/test_deployment.py` |
| Recovery and live refusal are drilled, not asserted | `scripts/drill_recovery.py`, `scripts/verify_authorisation.py` | run before each release |

Amendments to this constitution require: the diff, the reason, the tests that
still hold, and a note in `docs/ARCHITECTURE_AUDIT.md` under "Decision log".
