# MtaaGrid Auto — Repository Architecture Audit

**Audit date:** 2026-12-04 · **Commit at audit:** `3d2e39b` (`main`, clean tree)
**Auditor:** platform engineering (automated code inspection + test run)
**Scope:** the whole repository `~/Desktop/forex-autobot`

This is the required first deliverable before any M1 code. It records what
exists, what works, what is missing and what M1 must therefore build. Numbers
are from the inspected tree, not estimates.

---

## 1. Current architecture report

### 1.1 Stack (verified)

| Layer | Technology | Evidence |
| --- | --- | --- |
| Backend | Python 3.13.7, FastAPI 0.165.0, Pydantic 2.14.4, pydantic-settings | `app/main.py`, `.venv` |
| ORM / DB | SQLAlchemy 2.1.9, Alembic 1.20.1, SQLite (dev), psycopg 3.3.9 (prod) | `app/db/database.py`, `app/config.py` |
| Frontend | React 19 + Vite 6 + Tailwind 3 + Recharts 3 + lucide-react | `frontend/package.json` |
| Legacy UI | single-file HTML/JS dashboard | `dashboard/index.html` |
| MT5 | Python adapter + simulated backend + Windows HTTP bridge | `app/broker/mt5.py`, `bridge/` |
| cTrader | Open API transports (market data, account, orders) | `app/broker/ctrader*.py` |
| Observability | structured JSON logs, in-process metrics, Telegram notifier | `app/observability/` |
| Deployment | Dockerfile + compose (prod), nginx, systemd notes | `Dockerfile`, `deploy/` |

Backend size: **25,037 lines** across 97 modules. Tests: **653 passing**
(`pytest -q`, exit 0) in ~90 s.

### 1.2 Backend module map

```
app/
  config.py            pydantic Settings; refuse unsafe boot (live/execution flags)
  main.py              app factory, lifespan, static/console mounts, routers
  security.py          API key auth, rate limit, body limit, CSP/HSTS, request id
  safety.py            boot validation + forbidden-path regex (orders/execute/live/funding)
  api/                 8 routers (system, settings, market, research, paper, ai,
                       autotrader, ctrader) + schemas + serializers + safety middleware
  db/                  Base/session, bootstrap (quarantine legacy tables), 15 models
  broker/              BrokerAdapter ABC, cTrader (protocol/transport/account/orders/
                       execution), MT5 (simulated/bridge/native), errors, models
  execution/           engine (1745 lines), state ledger, control (durable kill switch),
                       tracker, events, autotrade, scheduler, readiness, authorisation,
                       validation, performance, runtime
  risk/                gate, sizing, readout
  strategies/          EmaTrend + EMA/RSI legacy + scoring + factory
  indicators/          EMA/RSI/MACD/ATR/ADX/BB/StochRSI/S-R
  backtest/            engine, metrics, sweep/walk-forward
  market_data/         providers, cTrader feed, synthetic, quality, storage, service
  paper/               paper-trading service
  runtime_config/      typed schema (604), service (509), store (202)
  observability/       logging, metrics, notifications
  ai/                  advisory explainer (cannot approve or execute)
```

### 1.3 Request/runtime flow

1. `security` middleware: request id → API key → rate limit → body limit →
   security headers. Public paths: `/`, `/app/*`, `/static/*`, health probes.
2. `SafetyMiddleware` refuses paths matching the order/execution/funding
   regex. Every response carries `X-MtaaGrid-Mode` and `X-Execution: disabled`.
3. Routers resolve settings through `app.runtime_config.runtime`, which
   overlays the database document onto the deployment `Settings`.
4. Execution path (opt-in): `api/routes_autotrader` → `ExecutionEngine` →
   `authorisation` gate → `risk/gate` → adapter `submit_order` → ledger
   (`execution_records` + `execution_events`).
5. `AutotradeScheduler` (off by default) re-evaluates readiness every tick and
   runs at most one cycle per interval.

### 1.4 Database schema today (9 migrations)

`candles`, `signals`, `backtest_runs`, `backtest_trades`, `paper_accounts`,
`paper_positions`, `paper_trades`, `execution_records`, `execution_events`,
`tracked_positions`, `broker_daily_state`, `broker_equity_snapshots`,
`execution_control`, `app_settings`, `settings_audit`. Head revision `0009`.

**There is no account entity, no broker-connection entity, no credential
store, no engine registry, no scoped configuration and no user/role table.**
Account identity today is implicit: one global `CTRADER_*` / `MT5_*` credential
set in `.env`, and a fixed list of five UI "scopes" (`paper`, `ctrader_demo`,
`ctrader_live`, `mt5_demo`, `mt5_live`) derived from settings.

### 1.5 Frontend map

17 pages behind a bespoke navigation shell (`frontend/src/App.jsx`):
Overview, Market Intelligence, Live Market, Signals, Strategy Center, Automated
Trading, Execution Centre, Trade Terminal, Broker Connections, Accounts, Risk,
Backtesting, Analytics, Economic Calendar, Notifications, Logs, Settings.

Settings is a 12-tab Settings Centre: 7 tabs generated from the backend schema
(`SectionForm` + `Field`), 5 state panels (brokers, accounts, trading mode,
execution permissions, security/audit). It never accepts a secret.

The shell polls `/api/status` every 15 s and derives the automation chip from
`automation.accounts.ready` — a broker-scope verdict, not the paper ledger.

---

## 2. Existing feature inventory (works today)

| Capability | Status | Notes |
| --- | --- | --- |
| Market data (8 instruments × 7 timeframes) | Working | seven FX pairs plus XAUUSD; M1–D1; synthetic (labelled) or read-only cTrader |
| Data quality report | Working | OHLC integrity, gaps, duplicates, staleness |
| Indicators | Working | 9 indicator families |
| EMA/RSI/ADX strategy | Working | `EmaTrendConfig`, deterministic, tested |
| Risk gate | Working | 16 enforced limits, explicit reject reasons |
| Position sizing | Working | pip value, lot step, contract size, conversion |
| Backtest + sweep + walk-forward | Working | no look-ahead, spread/commission/gaps |
| Paper trading | Working | isolated ledger, `PAPER` label |
| Execution ledger | Working | idempotency reserved before submission |
| Execution timeline | Working | `execution_events`, real broker numbers |
| Durable kill switch + daily counter | Working | survives restart, fails closed |
| cTrader market data | Working (demo, read-only) | verified by script |
| cTrader demo execution | Working (simulated + orders scope) | separate approval gate |
| MT5 adapter | Working (simulated backend) | Windows bridge implemented |
| Runtime settings (8 sections) | Working | validated, versioned, audited, hot-applied |
| Settings Centre UI | Working | 12 tabs, field-level errors, locked posture |
| API auth / rate limit / CSP | Working | mandatory outside development |
| Notifications | Working (optional) | Telegram, event allow-list |
| Autotrade loop | Working (off by default) | readiness re-checked each tick |

---

## 3. Existing integration status

| Integration | Reality |
| --- | --- |
| cTrader Open API | Two transports implemented (length-prefixed protobuf on 5035, JSON over WSS on 5036). Market data + trader info proven on a demo account by `scripts/ctrader_demo_verify.py`. The orders-scope path is environment-aware (AM-2: demo **and** live); **single account only**, credentials from `.env` for the shared provider, per account from the encrypted store for an engine. |
| cTrader OAuth | **Not implemented.** Tokens are static env values; no authorize/refresh flow. |
| MT5 native | `MT5PythonBackend` exists for Windows hosts; not executable on Ubuntu (correctly). |
| MT5 bridge | FastAPI bridge with token auth, demo guard, allow-list (`bridge/`). Tested with a fake `MetaTrader5`. **One terminal per bridge process**, not multi-session. |
| MT5 egress security | Token header over HTTP; TLS terminates at the bridge host. No mutual auth, no rotation. |
| PostgreSQL | Supported by configuration and refused fallback in production; not exercised by CI. |
| Redis | **Not used anywhere** despite being in the target topology. |
| Telegram | Implemented, optional, event allow-list. |
| Frontend build | `frontend/dist` committed; `/` redirects to `/app/`. |

---

## 4. Identified architectural gaps (blocking the target product)

**G1 — No account model.** No `TradingAccount`/`BrokerConnection`/credential
rows. One process = one credential set per broker, so "multiple accounts" is a
UI fiction (five derived scopes). Nothing can be added from the UI.

**G2 — Credentials only in `.env`.** No encryption at rest, no per-account
rotation, no masked read-back, no audit of who changed what.

**G3 — Configuration is one global document.** `AppSetting` is keyed by
section only. There is no broker/account/engine/strategy scope, no inheritance,
no per-scope version history and no rollback. `runtime.update_section` writes
the single global row.

**G4 — No engine registry or supervisor.** `execution/runtime.py` holds *one*
`ExecutionEngine` for the process; `RUNTIME.engine` is a single slot. There is no
per-account worker, no engine state machine persisted anywhere, no heartbeat
table. Two accounts cannot trade concurrently.

**G5 — No users, roles or permissions.** A single shared API key, `actor` is
"api-key"/"local-operator". Ownership enforcement cannot exist without users;
M1 introduces `owner_scope` so the boundary exists before authn is expanded.

**G6 — No live-account authorisation workflow.** Live is refused globally
(correct), but there is no per-account record of a request/approval/revocation,
so M7 cannot activate one account without code.

**G7 — No portfolio analytics across accounts/currencies.** `panel_risk`
aggregates only same-currency broker panels; there is no FX conversion layer.

**G8 — No Redis coordination, no worker health table, no gateway health table.**
Continuous multi-process operation is designed but not yet represented.

**G9 — Migration coverage.** `db/bootstrap.py` creates missing tables on SQLite
outside Alembic; CI never runs the migration chain against PostgreSQL.

**G10 — Documentation gap.** No whitepaper and no constitution existed, although
project rules require implementation to be checked against both. Both are now
written (`docs/WHITEPAPER.md`, `docs/CONSTITUTION.md`).

---

## 5. Proposed database changes (M1 slice)

New tables (migration `0010_multi_account_foundation`):

| Table | Purpose | Key constraints |
| --- | --- | --- |
| `broker_connections` | Broker endpoint per environment | unique `name`; index `(broker, environment)`; status |
| `trading_accounts` | One funded account, UUID identity | unique `(owner_scope, name)`; index `(broker, environment)`, `(owner_scope, status)`; soft delete |
| `account_credentials` | Encrypted secret blob per account | unique `account_id`; text ciphertext; `fields` names only |
| `trading_engine_records` | Durable engine registration | unique `account_id`; state + heartbeat + error state |
| `configuration_entries` | Partial config at a scope | unique `(scope_type, scope_id, section)`; JSON values; version |
| `configuration_revisions` | Append-only config history | index `(scope_type, scope_id, section, version)` |

Deliberately **not** added in M1: users/roles, worker health, gateway health,
per-account market data and positions (they arrive with the engines that own
them in M4).

---

## 6. Proposed frontend changes

1. **Account registry panel** inside Settings → Account registry: create,
   edit, disable, delete; per-account currency, symbols, timeframes, strategy,
   execution mode; write-only credential form; verification state;
   live-authorisation request state.
2. **Configuration centre panel**: scope picker (global/broker/account/engine/
   strategy), section editor reusing the generated `Field` rendering, effective
   values with provenance, preview-before-save, revision list and rollback.
3. Engine state visible per account (registered/state/heartbeat) — read-only in
   M1, controls in M4.
4. No new dead controls: every control added here calls a working endpoint.

---

## 7. Proposed backend changes

1. `app/credentials/` — Fernet authenticated encryption, key from
   `CREDENTIAL_ENCRYPTION_KEY` (rotation via `CREDENTIAL_ENCRYPTION_KEY_PREVIOUS`),
   fail-closed when unconfigured, plaintext never logged.
2. `app/accounts/` — services for connections, accounts, credentials,
   verification, live authorisation, engine registration; owner-scope checks;
   audit rows via the existing `settings_audit` table.
3. `app/config_registry/` — scoped entries, precedence resolver
   (global→broker→account→engine→strategy), preview, versions, rollback,
   delegation of the `global` scope to the existing runtime settings service.
4. Routers `/api/accounts`, `/api/broker-connections`, `/api/config` (names
   avoid the forbidden order/execution/live segments).
5. Alembic `0010`; `scripts/verify_postgres.py` to prove the chain on
   PostgreSQL.
6. `Settings` gains the encryption-key setting and refuses to boot
   staging/production without it.

---

## 8. Security assessment

**Strengths.** Fail-closed boot validation; no order route; constant-time key
comparison with a rotation window; rate limiting with a smaller write budget;
CSP/HSTS/nosniff/frame-deny; secret redaction in logs; `SecretStr` credentials;
idempotent execution ledger; durable kill switch that fails closed; readiness
that never claims to be ready without a routed account.

**Weaknesses addressed by M1.**
1. Secrets are plaintext in `.env` only — M1 adds encryption at rest for
   account credentials.
2. No per-account credential scoping, so a leaked process env leaks every
   account's broker access — M1 scopes credentials per account row.
3. `actor` is not authenticated, so audit rows cannot attribute a change to a
   person. M1 records the actor label honestly and marks it coarse.
4. New risk: accepting credentials over HTTP. Mitigations: write-only
   endpoints, `no-store` on `/api`, body-size limit, values never echoed,
   redacted audit, and the existing refusal of an unhardened deployed
   environment.

**Explicit non-claims.** No live order has been placed by this platform; no
live account is read or traded; MT5 execution has never run against a real
Windows terminal in this repository's test suite.

---

## 9. Decision log

| # | Decision | Reason |
| --- | --- | --- |
| D1 | Extend the existing app; do not rewrite | 25k lines of tested behaviour; constitution Art. 6 |
| D2 | Reuse `runtime_config.schema` for scoped configuration | One typed definition drives validation, metadata and UI; no drift |
| D3 | Delegate `global` scope writes to the existing settings service | Single source of truth, existing audit and hot-apply |
| D4 | Store scoped entries as *partial* documents | Missing keys inherit; no full section copy per account |
| D5 | Encrypt credentials with Fernet, key in `.env` | Authenticated encryption, key rotation, no custom crypto |
| D6 | Live authorisation records a request but cannot activate in this build | `LIVE_TRADING_ENABLED` remains refused; workflow + audit now, money path later |
| D9 | **AM-1 (M8):** live trading, MT5 live and cTrader live become reachable behind a ten-condition conjunction | A production build cannot ship "live is unrepresentable". Non-accidentality is preserved by `Settings.live_trading_permitted` (production gate + phrase + authenticated API + per-account authorisation) instead of by refusal. Supersedes D6's second clause |
| D10 | No HTTP order route is added with live enablement | Orders stay inside a per-account engine; the browser can request authorisation, never a fill. Keeps `FORBIDDEN_REQUEST_PATTERN` and the middleware unchanged |
| D11 | **AM-2 (M9):** MT5 and cTrader are first-class in *both* environments; no adapter is demo-only by construction | AM-1 made live representable but four adapter refusals made it unreachable (the Windows gateway rejected `environment=live`, `mt5_connection` refused a non-demo `MT5_ENVIRONMENT`, the cTrader read-only provider refused a live declaration, and `TRADING_MODE=live` plus the live autotrader were unrepresentable). "Locked" is a missing feature, not a safety property: the conjunction, the production gate, the transport switches and the per-account authorisation are the safety. Supersedes the demo-only clauses of D6/D9 |
| D12 | The Windows gateway gets its own `MT5_BRIDGE_ALLOW_LIVE` (default `false`) and a `live_authorised` claim in the session request | Two hosts, two operators, one decision. The gateway cannot read the account database, so it can only **refuse** a live session — a single compromised host cannot spend money alone |
| D13 | **M10:** bulk engine control is a *loop over the existing per-engine route*, not a second code path | One action applied to N engines must not become a second place where a start is authorised. `bulk_control` calls the supervisor method per engine, reports each refusal separately, and adds no capability: an engine that cannot start alone cannot start in a fleet |
| D14 | **M10:** the console's sign-in surface is chosen from a **public** `GET /api/auth/status`, not from a 401 | A 401 cannot distinguish "wrong password" from "no users on this deployment", and the API-key prompt would appear on a deployment that expects a password. The route returns three booleans and nothing about a person |
| D15 | **M10:** live-trading copy is rendered from `/api/status.live_trading` and never restated | Five console sentences that said live was impossible stayed after AM-1/AM-2 made it conditioned. Article 4 is honesty in both directions; `tests/test_console_live_copy.py` fails the build if a stale claim returns |
| D16 | **M10:** an account is editable through PATCH, with `broker`/`environment` still immutable | Retiring and recreating an account to change its strategy loses the console's history and invites a demo record being recreated as live. The service already refused those two fields; the UI now exposes the rest |
| D7 | `owner_scope` column instead of a user table in M1 | Enables isolation tests now; users/roles arrive with real authn |
| D8 | Route names avoid `orders|execute|execution|live|funding` | The safety middleware must never be weakened for a new feature |

---

## 10. M1 implementation plan

See `docs/M1_PLAN.md` for the working plan, acceptance criteria and the
verification commands. In short:

1. Credential encryption module + settings + `.env.example`.
2. Models and migration `0010`.
3. Account/connection/credential services with owner-scope and demo/live
   isolation.
4. Configuration registry with inheritance, preview, revisions, rollback.
5. Three routers + wiring; engine registration foundation.
6. Settings Centre panels: Account registry, Configuration centre.
7. Tests: encryption, accounts, registry, migrations; regression of the
   existing 653 tests.
8. Documentation update and a security review note.

---

## 11. Post-M2 status (2026-12-04)

This section records what changed after the audit above. It is append-only: the
original findings stay for the record.

| Gap | Status | Evidence |
| --- | --- | --- |
| G1 no account model | **Closed** | `trading_accounts`, `broker_connections`, `account_credentials`, `trading_engine_records` (M1) |
| G2 credentials only in `.env` | **Closed** | Fernet encryption at rest, per-account blobs, write-only API, rotation support |
| G3 one global configuration | **Closed** | `configuration_entries` + revisions with five scopes and provenance (M1) |
| G4 no engine registry/supervisor | **Partially closed** | Durable one-engine-per-account registration (M1); supervision and workers remain M4 |
| G5 no users/roles | **Unchanged by design** | `owner_scope` isolates data; M1.5 introduces real principals |
| G6 no live authorisation workflow | **Partially closed** | Per-account request/record/revoke with actor + timestamp; activation refused by the deployment |
| G7 no cross-currency analytics | Open | M6 (needs a rate source, not an assumption) |
| G8 no Redis / worker health | Open | M4/M7 |
| G9 migrations not exercised on PostgreSQL | **Partially closed** | Chain runs on SQLite in tests; PostgreSQL DDL rendered; `scripts/verify_postgres.py` ready for the operator |
| cTrader OAuth missing | **Closed** | `app/broker/ctrader_oauth.py` + `/api/ctrader/oauth/*` |
| cTrader single-account only | **Closed for reads and the execution seam** | `app/broker/ctrader_session.py`, `app/broker/ctrader_account_execution.py`; engine wiring is M4 |
| MT5 single-terminal bridge | Open | M3 (multi-session gateway) |

**New risks introduced and mitigated**

1. *Token handling.* Tokens are now per account and refreshable. Mitigations:
   encrypted storage, masked responses, no token in logs or URLs, single-use
   refresh handled by merging the new pair atomically.
2. *Session fan-out.* One session per account means more connections. Mitigated
   by short-lived sessions per request, a per-session rate limiter, and the
   existing retry/backoff policy; a pooled session manager belongs to M4 where
   an engine owns its account's connection.
3. *Authorisation state is process-local.* A restart loses pending OAuth flows.
   Mitigated by documenting the manual code exchange, which is the supported
   recovery path; a pending flow never grants anything on its own.

---

## 12. Post-M3 status (2026-12-04)

| Gap | Status | Evidence |
| --- | --- | --- |
| MT5 single-terminal bridge | **Closed for multi-account reads and the execution seam** | `bridge/mt5_bridge/{accounts,worker,manager,service}.py`, `app/broker/{mt5_gateway,mt5_account}.py` |
| MT5 verification refused with a milestone | **Closed** | `MT5Verifier` reads a real snapshot through the gateway; `MT5_GATEWAY_NOT_CONFIGURED` when unset |
| Per-account engine supervision | Open | M4: the adapter exists; the supervisor that owns it does not |
| Redis coordination | Open | M4/M7 |
| Users/roles | Open | M1.5 |

**New risks introduced and mitigated**

1. *One process per account multiplies resource use.* Mitigated by
   `MT5_BRIDGE_MAX_SESSIONS`, idle TTL reaping, and a per-request Linux client
   that leaves the session parked for reuse.
2. *Credentials now travel over the wire to the gateway.* Mitigated by the
   existing bearer token over TLS, no persistence on the gateway, memory-only
   worker state, and refusal logs that contain only codes.
3. *A hung terminal can block a worker.* Mitigated by a call timeout that stops
   the process and reports `WORKER_TIMEOUT`; recovery is an explicit restart of
   the same identity.
4. *The gateway can be pointed at an arbitrary executable.* Mitigated by an
   absolute-path rule plus `MT5_BRIDGE_TERMINAL_ROOT` containment.
