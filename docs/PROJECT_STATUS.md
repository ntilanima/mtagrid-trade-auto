# Project status — M1 to M8

One page that answers three questions: what is built, what has been proven, and
what is still waiting on a human with a broker account.

Generated at the end of M8. Every claim below names the command or test that
supports it; nothing here is asserted from memory.

---

## 1. Milestones

| Milestone | Delivered | Commit |
| --- | --- | --- |
| **M1** | Multi-account foundation: 6 tables, Fernet credential encryption, account CRUD with owner-scope isolation, live-authorisation request/revoke, scoped configuration registry with provenance/preview/revisions/rollback, console panels | `52006fc` |
| **M2** | cTrader per account: OAuth 2.0, token refresh, read-only sessions with an 11-type allow-list, discovery, symbols, trendbars, reconcile, P&L, deals, honest equity, verification script | `a7179a5`, `a5e6da4` |
| **M3** | MT5 Windows gateway: one terminal process per account, authenticated gateway API, Linux client, per-account adapter, verification, recovery | `4d170c0` |
| **M4** | Independent supervised engines: durable state machine, one worker per account, start/pause/resume/stop/restart/emergency stop, per-account risk context, idempotent submission | `8de514c` |
| **M5** | Risk from broker facts: broker-grid sizing, notional exposure caps, durable per-account trading day, seven protective policies, account-scoped halt and release | `3afc0e2` |
| **M6** | Trading Command Centre: one durable snapshot, ledger analytics with unknowns excluded, notification events with a no-send preview, console snapshot page | this release |
| **M7** | Production deployment: process-per-engine isolation, shared readiness report, systemd and Compose gated on preflight, recovery and authorisation drills, orchestration soak | this release |
| **M8** | Live enablement (AM-1): live trading, MT5 live and cTrader live become reachable behind a ten-condition conjunction, a production gate, a per-account authorisation and environment-match enforcement — with no HTTP order route and no funding path. `tests/test_live_enablement.py` plus the amended constitution | this release |
| **M9** | Broker enablement (AM-2): MT5 **on** and cTrader **on**. The four adapter-level demo-only refusals are removed, a live MT5 session is carried by the Windows gateway behind its own `MT5_BRIDGE_ALLOW_LIVE`, `TRADING_MODE=live` becomes representable only while the conjunction holds, and the cTrader read/autotrade path works live. `tests/test_live_brokers.py` plus the AM-2 amendment | this release |
| **M10** | Console parity (Article 6.5): engine fleet page + `POST /api/engines/bulk`, account editing, user sign-in behind `AUTH_USERS_ENABLED` (`GET /api/auth/status`), the cTrader live acknowledgement on the exchange, and live posture reported from `/api/status` instead of restated. `tests/test_console_live_copy.py`, `tests/test_console_auth.py`, `tests/test_engines_api.py` | this release |

Each milestone followed the constitution: migrations run, tests pass, documentation
is updated, and the security implications are reviewed (`docs/CONSTITUTION.md`).

---

## 2. What is proven here (and how to re-prove it)

```bash
.venv/bin/python -m pytest -q                      # the whole suite
.venv/bin/python scripts/preflight.py              # deployment readiness
.venv/bin/python scripts/drill_recovery.py         # restarts cannot re-arm trading
.venv/bin/python scripts/verify_authorisation.py   # live is conditioned, and the gate closes
.venv/bin/python scripts/soak_demo.py --engines 4 --seconds 30
cd frontend && npm run build                       # the console compiles
```

The drills and the soak need no broker, no credential and no network: they run
against a temporary SQLite database and the platform's own rules.


---

## 3. What needs an operator (and cannot be faked)

These are the only items left. Each one is a command or a click, and each one
produces evidence the repository cannot produce by itself.

### 3.1 A real cTrader demo session — **DONE (2026-12-04)**

```bash
python -m app.credentials.cipher --generate        # once, into .env
# register demo account + OAuth client in the console
python scripts/verify_ctrader.py                   # process-level, read-only
python scripts/verify_ctrader_account.py --account <uuid> --symbols
```

Proven against `demo.ctraderapi.com`: OAuth application and account auth, token
validity, 20 real EURUSD H1 bars (`is_synthetic=False`), discovery of 1,004
symbols, real instrument specs (EURUSD id=1, 5 digits, 100,000 contract),
published balance/equity (997.86 / 997.86), an empty book, and the account's own
encrypted credential path. Transcripts are in `docs/M2_PLAN.md`.

Still open on this account: order submission, deal-history reconciliation, and a
running engine. `execution_mode=demo`, so a start submits real demo orders — the
engine record is registered and left `STOPPED` with `desired_state=None`.

### 3.2 The MT5 gateway on a Windows host

Follow `docs/MT5_BRIDGE.md`: `py -3.12 -m venv`, `pip install -r
bridge/requirements.txt pywin32`, `python -m mt5_bridge.service --foreground`, then
`install`/`start`. Set `MT5_BRIDGE_URL`/`MT5_BRIDGE_TOKEN` on the Linux side and
read `GET /api/accounts/{id}/snapshot`.

Proves: the gateway's per-account process model and the Linux client against a real
terminal.

### 3.3 The PostgreSQL migration chain

```bash
POSTGRES_VERIFY_URL=postgresql+psycopg://user:pass@host:5432/postgres \
  python scripts/verify_postgres.py
```

Proves: migrations 0001→0013 run on PostgreSQL, not only on SQLite. Until this runs,
the DDL has been rendered but not executed online on this workstation.

### 3.4 One engine, end to end, then restarted

```bash
curl -X POST localhost:8000/api/engines/<engine-id>/start
curl -s localhost:8000/api/engines | python -m json.tool
# restart the API, then:
curl -s localhost:8000/api/engines | python -m json.tool   # STOPPED, desired STOPPED
```

Proves: the first real tick, the first real order decision and the recovery rule
against a live session. `scripts/drill_recovery.py` already proves the rule; this
proves the wiring.

---

## 4. Known limits, stated once

* **Live trading is locked.** Three independent refusals stand between the API and a
  real-money order (settings, authorisation, adapters) and
  `scripts/verify_authorisation.py` checks all of them.
* **One API process owns the engines.** The supervisor's ownership claim is per
  process; scale engines (process mode), not API replicas.
* **Engine isolation is optional.** `ENGINE_RUNNER=thread` is the default so a
  laptop behaves like a laptop; production compose and systemd use `process`.
* **Readiness is a snapshot.** `/livez`, `/ready` and `scripts/healthcheck.sh`
  cover continuous monitoring.
* **The console polls.** There is no websocket; the command centre refreshes every
  five seconds and never opens a broker session.
* **Performance counts settled ledger rows**, not open positions, and rows without a
  broker-reported profit are excluded rather than counted as zero.

---

## 5. Repository map for a new maintainer

| Path | What lives there |
| --- | --- |
| `app/accounts/` | account registry, credentials, verification, per-account sessions |
| `app/broker/` | adapters, gateway client, cTrader OAuth/session/execution |
| `app/engines/` | state machine, service, worker, supervisor, policies, child runner |
| `app/execution/` | ledger, kill switch, shared gate wiring, per-account submission |
| `app/risk/` | gate, sizing (research and broker), exposure, account trading day |
| `app/command_centre/`, `app/analytics/` | durable snapshot and realised performance |
| `app/deployment/` | readiness checks |
| `bridge/mt5_bridge/` | the Windows gateway |
| `frontend/` | React operator console |
| `docs/` | whitepaper, constitution, per-milestone plans, deployment and runbooks |
| `scripts/` | verification, preflight, drills, soak, backup/restore |
