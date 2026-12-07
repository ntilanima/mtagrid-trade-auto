# MtaaGrid Auto — Multi-Agent Trading Intelligence and Execution Architecture Audit

**Audit date:** 2026-12-07
**Repository:** `~/Desktop/forex-autobot` (`git@github.com:ntilanima/mtagrid-trade-auto.git`)
**Commit audited:** `cd7c810` — *"The admin hears everything, gold sizes itself, and no session exists without an account"*
**Branch:** `main` (in sync with `origin/main`)
**Working tree at end of audit:** clean — the only new file is this report
**Auditor posture:** read-only. No source file, schema, migration, environment value,
credential or broker session was modified, created or removed. No order was submitted
to any broker. No migration was run. No branch or commit was changed or pushed.

---

## 0. Method, and how to read this document

The task is an audit of an **existing** application against a target architecture
(SCOUT → ANALYST → SKEPTIC → DATA GUARD → RISK → PORTFOLIO GUARD → SUPERVISOR →
EXECUTOR → LOGGER). Conclusions below are anchored to evidence: a file and line
range, a route, a database row count, or a command that was actually run.

Rules applied throughout:

1. **A rendered page is not proof of behaviour.** Every "the console shows X" claim
   was traced to the endpoint or service that produces X.
2. **A connection is not proof of execution capability.** MT5 and cTrader are
   assessed separately, and "simulated" is kept distinct from "real transport".
3. **A configuration is not proof of enforcement.** Each safety claim was traced to
   the code path that raises or returns a refusal, not to the flag that documents it.
4. **Where something could not be proven, it is marked unproven** rather than
   inferred from the documentation, the changelog, or the UI.
5. **Nothing was executed that could reach a broker order endpoint.** The test suite
   was run because it uses in-memory and simulated adapters, and because
   `APP_ENV=test` structurally forbids live trading (`app/config.py:20-23`,
   `LIVE_ENVIRONMENTS = ("staging", "production")`).

### 0.1 Commands actually executed

| # | Command | Result |
|---|---|---|
| 1 | `git status -sb && git log --oneline -3 && git branch -a` | `main...origin/main`, HEAD `cd7c810`, clean before; report-only afterwards |
| 2 | `.venv/bin/python -V` | `Python 3.13.7` |
| 3 | `find app -name '*.py' \| xargs wc -l` | 158 files, **50,974** lines |
| 4 | `grep -c '__tablename__' app/db/models.py` | **27** tables |
| 5 | `ls migrations/versions/*.py \| wc -l` | **21** migrations, head `0021_paper_ledger_per_account` |
| 6 | `grep -rn '@router\.(get\|post\|put\|patch\|delete)' app/api/*.py \| wc -l` | **163** handlers across **21** routers |
| 7 | `grep -c 'def test_' tests/*.py` | **1,596** test functions in **114** files |
| 8 | `.venv/bin/python -m pytest -q -p no:warnings` | **1,685 passed, 0 failed, 0 skipped, exit 0** |
| 9 | read-only evaluation of `Settings` + `ExecutionAuthorisation` | live posture in §0.2 |
| 10 | read-only `psycopg` SELECT (`default_transaction_read_only=on`) | account/control counts in §0.2 |
| 11 | `grep`/`sed` inspection of ~60 modules across `app/`, `frontend/src/`, `docs/`, `tests/` | cited inline |

The full pytest log is at `/tmp/audit_pytest.log` (25 lines, `EXIT=0`, 1,685 progress
marks, no `F`, no `E`, no `s`). Note that this project's pytest run does not print
the trailing `N passed in …s` summary line in this environment; the exit code and
the absence of failure markers are the evidence, and a targeted re-run
(`pytest tests/test_validation.py`) reproduced `PYTEST_EXIT=0`.

### 0.2 The deployment state this audit found (reported, not changed)

The live `.env` (mode `0600`, 6,688 bytes) does **not** match the safety baseline the
audit brief assumed. Resolved through the application's own configuration objects:

```
trading_mode           = paper
app_env                = staging
live_trading_enabled   = True          <-- brief assumed false
live_trading_permitted = True
live_blocking_reasons  = []            <-- the AM-1 conjunction is fully satisfied
acknowledgement_ok     = True          <-- LIVE_TRADING_ACKNOWLEDGEMENT matches the phrase
layer_enabled          = True
environment            = live
is_safe                = True
demo_allowed           = True
live_allowed           = True
broker_order_capable   = True
mt5_simulated          = False
ctrader_exec_simulated = False
routing                = ctrader_only
```

Database state (PostgreSQL, read-only transaction, no writes):

```
trading_accounts (4):  mt5/disabled/demo/deleted/revoked
                       ctrader/disabled/demo/deleted/revoked
                       mt5/demo/demo/verification_pending/not_requested
                       ctrader/demo/demo/verified/not_requested
execution_control:     ('ctrader', halted=false, '')
                       ('global',  halted=true,  'operator emergency stop')
execution_events: 13   settings_audit: 113   notification_events: 1,833   users: 1
configuration_entries: 0   configuration_revisions: 0
```

**Interpretation, stated precisely.** This deployment *is* authorised for real money
by configuration, and both adapters are wired to their real transports. A live order
is nevertheless impossible **right now**, and not because of a single switch:

1. no account is live — both active accounts are `environment=demo`,
   `execution_mode=demo`, `live_authorisation_state=not_requested`, so
   `app/execution/account_sessions.py:resolve()` has no eligible live account
   (Article 1.1 conditions 8–9);
2. the **global** kill switch is engaged (`'operator emergency stop'`), read back on
   every submission (`app/execution/engine.py:326-355`,
   `app/execution/account_engine.py:161-189`);
3. the signal-to-order driver is off (`CTRADER_DEMO_AUTOTRADE_ENABLED=false`,
   refusal at `app/api/routes_autotrader.py:795-806`).

That is defence by **operational state**, not by configuration. Two of those three
barriers are one authenticated API call away from removal
(`POST /api/autotrader/release`, `POST /api/autotrader/ticket`), and the third is a
per-account authorisation this console can grant
(`POST /api/accounts/{account_id}/authorisation`). Carried into §14 and §17 as
**P0-1**.

---

## 1. Executive summary

**Verdict.** MtaaGrid Auto is a *substantially built, unusually honest
single-deployment trading platform* with a strong deterministic risk gate, real (not
decorative) broker protocol implementations, durable idempotency, and a test suite
that actually runs and passes. It is **not** a multi-agent platform, and three of its
layers — execution authorisation, aggregate portfolio risk, and the audit trail — are
weaker than both its documentation and its own console claim.

**What is strong (verified, not asserted):**

* **A deterministic risk gate with ~30 named checks** (`app/risk/gate.py:120-351`):
  safe-mode, direction, instrument, reward/risk, spread, daily/weekly/monthly loss,
  drawdown, consecutive losses, session, data gaps, quote freshness, currency
  concentration, daily trade cap, open-position caps, per-symbol caps, duplicate
  symbol, position-size validity, max trade risk, max open risk. Pure Python; no AI
  is anywhere on the path (`app/ai/explainer.py` is read-only and cannot approve or
  execute).
* **Idempotency that survives a restart.** The ledger reservation is committed to the
  DB *before* the broker is called, guarded by
  `UniqueConstraint("broker", "client_order_id")` (`app/db/models.py:226-232`); a
  repeated signal returns the existing outcome instead of a second order
  (`app/execution/engine.py:920-950`).
* **A durable, fail-closed kill switch** with a global scope and a per-account scope;
  an unreadable control row is treated as *halted*
  (`app/execution/control.py:1-30`, `app/execution/account_engine.py:161-189`).
* **Real cTrader protocol work.** Protobuf encode/decode for `ProtoOANewOrderReq`
  (2106), `ProtoOAAmendPositionSLTPReq` (2110), `ProtoOAClosePositionReq` (2111),
  `ProtoOAOrderCancelReq` (2108), `ProtoOAReconcileReq` (2124) and
  `ProtoOADealListReq` (2133) (`app/broker/ctrader_execution_transport.py:16-27`,
  `app/broker/ctrader_orders.py`). Not a stub.
* **A real MT5 path**: in-memory simulated terminal, an HTTP bridge running the
  official `MetaTrader5` package on a Windows host (`bridge/mt5_bridge/`, 11 modules),
  and a native `MetaTrader5` backend (`app/broker/mt5.py:659-700`).
* **Account identity is a precondition, not a convenience** (AM-4):
  `app/execution/account_sessions.py` is the single answer to *whose* adapter is
  built, with five named refusals.
* **1,685 tests, 0 failures, 0 skips, exit 0**, covering migrations, security,
  authorisation, live-enablement refusal, console static honesty checks and a
  headless-Chrome render smoke test.


**What is weak or missing — the findings that matter:**

| ID | Finding | Priority |
|---|---|---|
| P0-1 | The deployment is **live-authorised by configuration** (`LIVE_TRADING_ENABLED=true`, `EXECUTION_ENVIRONMENT=live`, phrase present, both adapters real). Only operational state (kill switch, no live account, autotrade off) stands between it and a real order. | P0 |
| P0-2 | `TRADING_MODE` is **not an execution gate anywhere**. Every one of the 20 hits for `trading_mode` in `app/` is reporting, validation or a docstring (`command_centre/service.py:157`, `safety.py:58,91`, `main.py:106,267`, `routes_*.py`, `config.py:1066-1100`); none is an execution decision, and `app/execution/` contains no reference at all. The asymmetry is deliberate but one-directional: `TRADING_MODE=live` is *refused* unless the conjunction holds (`config.py:743-750`), yet `TRADING_MODE=paper` beside a **satisfied** conjunction boots — the label may not overstate the fact, but it may understate it. "Paper mode cannot route live" is therefore **false as a configuration property**. | P0 |
| P0-3 | The console **hardcodes a false safety claim**: "Live trading — LOCKED / Permanently disabled in this build: LIVE_TRADING_ENABLED=false … No live order is possible in this build" (`frontend/src/pages/settings/panels.jsx:221,223,242`; `SettingsCentre.jsx:312`), while the same pages render the server's true `livePermitted`. The static guard (`tests/test_console_live_copy.py:30-42`) does not list these strings, so it passes. | P0 |
| P0-4 | **No cryptographic execution authorisation exists.** No account/broker/instrument/direction/volume/SL/TP/time-limited, single-use, verifiable token is handed from a supervisor to an executor. Decision and submission share one object graph (`ExecutionEngine.submit → _submit_one`; `AccountExecutionEngine.execute`). | P0 |
| P1-1 | **A LOGGER failure does not block new orders.** `ExecutionEngine._event` swallows store errors by explicit design (`app/execution/engine.py:380-434`, "an audit outage must not stop trading"). | P1 |
| P1-2 | **The audit trail is not tamper-evident.** No hash, chain, HMAC or signature in `app/execution/events.py`, `app/execution/state.py` or `app/observability/store.py`; append-only by discipline only. | P1 |
| P1-3 | **No portfolio-level aggregation.** Exposure is computed per account from that adapter's own positions (`app/risk/exposure.py:146`, called at `app/execution/account_engine.py:275`). Nothing aggregates across accounts or engines; a `PORTFOLIO GUARD` does not exist. | P1 |
| P1-4 | **No independent challenge layer.** One process evaluates a strategy, sizes it, gates it and submits it. No second opinion, no veto artefact, no disagreement record. | P1 |
| P1-5 | **No economic-events source.** `grep -rn calendar app --include=*.py` finds nothing; the calendar page says so honestly (`frontend/src/pages/CalendarPage.jsx:30`). SCOUT's event awareness is impossible today. | P1 |
| P1-6 | **No CI, no linter, no type checker, no coverage.** No `.github/workflows`, no `pyproject.toml`, no `mypy`/`ruff`/`coverage` in `requirements.lock`. Quality rests on tests run by hand. | P1 |
| P2-1 | No server push: the console polls (15 s); no FastAPI `WebSocket` endpoint exists anywhere in `app/api/`. | P2 |
| P2-2 | Rate limiting is process-local (in-memory deque), reset by restart or a second worker (`app/security.py:270-322`). | P2 |
| P2-3 | The layered configuration registry is implemented but **unused**: `configuration_entries = 0`, `configuration_revisions = 0`. Per-account scoping therefore falls back to deployment values in practice (`app/engines/factory.py:67-106`). | P2 |
| P2-4 | Very large modules concentrate authority: `accounts/service.py` 1,871 · `execution/engine.py` 1,748 · `auth/service.py` 1,574 · `routes_autotrader.py` 1,487. | P2 |

**Biggest architectural weakness (one sentence).** The platform **decides and
executes inside the same trust domain** — the object that computes the risk decision
is the object that sends the order — so every guarantee about *who authorised what*
rests on in-process state and operational discipline rather than on a verifiable,
separated authorisation artefact.

---

## 2. Actual technology stack (verified)

| Layer | Technology | Version evidence |
|---|---|---|
| Language | CPython | `3.13.7` (`.venv/bin/python -V`) |
| API framework | FastAPI + Starlette middleware | `fastapi==0.165.0` (`requirements.lock`) |
| Server | Uvicorn (standard extras) | `requirements.txt` |
| ORM / DB | SQLAlchemy 2.0, Alembic 1.20.1, psycopg 3 | `requirements.lock`; 21 migrations |
| Runtime DB (this host) | PostgreSQL (`postgresql+psycopg`) | `.env` scheme; compose pins `postgres:16-alpine` |
| Dev DB | SQLite (`sqlite:///./mtaagrid_auto.db` default) | `app/config.py:155` |
| Validation | Pydantic 2 + pydantic-settings | `requirements.lock` |
| Data | pandas 3.1.2, numpy 2.5.5 | `requirements.lock` |
| Crypto | cryptography 51.0.1 (Fernet = AES-CBC + HMAC-SHA256) | `app/credentials/cipher.py:9,37` |
| HTTP client | httpx 0.29.0 | `requirements.lock` |
| Brokers | cTrader Open API (Protobuf/JSON over WebSocket, 5035/5036); MetaTrader5 | `app/broker/ctrader_*.py` (13 modules), `app/broker/mt5*.py` (5 modules) |
| Frontend | React 19, Vite 6, Tailwind 3, recharts 3, lucide-react | `frontend/package.json` |
| Frontend tests | No runner. Static Python assertions + headless-Chrome smoke | `tests/test_console_*.py` (9 files) |
| Deployment | Docker Compose (prod), nginx, systemd | `docker-compose.prod.yml`, `deploy/` |
| Logging | Structured JSON + redaction filter + request-id correlation | `app/observability/logging.py:1-19` |
| Metrics | In-process counter/gauge registry, no exporter | `app/observability/metrics.py:1-12` |
| AI | **None.** Deterministic rule-based explainer only | `app/ai/explainer.py` (1 module) |

Deliberate non-dependencies worth naming: no LLM SDK, no Celery/Redis, no Prometheus
client, no message broker, no JavaScript test framework.


---

## 3. Repository and codebase health

| Metric | Value | Note |
|---|---|---|
| Backend Python files / lines | 158 / **50,974** | `find app -name '*.py'` |
| Largest modules | `accounts/service.py` 1,871 · `execution/engine.py` 1,748 · `auth/service.py` 1,574 · `api/routes_autotrader.py` 1,487 · `broker/mt5.py` 1,469 | concentration risk (§19) |
| Database tables | **27** | `app/db/models.py` |
| Migrations | **21**, head `0021` | `migrations/versions/` |
| API routers / handlers | **21** / **163** | `app/api/*.py` |
| Frontend files / page lines | 48 / 8,712 | `frontend/src` |
| Test files / functions / collected | 114 / 1,596 / **1,685** | `tests/` |
| Test result (this audit) | **exit 0, 0 failed, 0 skipped** | `/tmp/audit_pytest.log` |
| CI | **none** | no `.github/workflows` |
| Lint / types / coverage | **none configured** | no `pyproject.toml`; no ruff/mypy/coverage in lock |
| Git hygiene | clean tree, linear history, descriptive commits | `git log --oneline` |
| Dependency pinning | exact pins in `requirements.lock`, ranges in `requirements.txt` | reproducible installs |

**Health judgement.** The repository is in good order for a single-maintainer
project: dependencies are pinned, migrations exist for every schema change, the suite
runs from a clean checkout, and module docstrings state the design intent *and the
failure mode the module exists to prevent* — a genuinely rare discipline. The
weaknesses are **process** weaknesses: no CI to run the 1,685 tests on push, no static
analysis, no coverage figure. "The suite is green" is therefore a claim about one
machine at one moment.


---

## 4. Existing functionality inventory

Classification vocabulary: **V** = implemented and verified (traced to enforced code,
with tests) · **IUV** = implemented, not verified against a live counterparty ·
**PART** = partially implemented · **MOCK** = simulated by design · **PH** =
placeholder · **MISS** = missing · **BROKEN** = broken · **SEC** = security concern.

| # | Module (console page) | Frontend | Backend | Endpoints | Verdict |
|---|---|---|---|---|---|
| 1 | **Command Centre** (627 ln) | readiness card, per-scope reasons, activity feed | `app/execution/readiness.py` (130 ln), `app/command_centre/`, `routes_command_centre.py` | `/api/command-centre`, `/activity` | **V** — readiness derived from five account scopes, paper excluded (`readiness.py:44,120`) |
| 2 | **Market Intelligence** (598 ln) | charts, indicators, commentary | `app/indicators/`, `app/services/analysis.py`, `app/ai/explainer.py` | `/api/analysis/indicators`, `/api/analysis/scan`, `/api/ai/explain` | **V** for computation; AI is deterministic, `advisory_only=True` |
| 3 | **Live Market** (397 ln) | bid/ask, spread, freshness | `app/market_data/quotes.py` (read-only cTrader session), `synthetic.py` | `/api/quotes`, `/quotes/start`, `/quotes/stop` | **IUV** — real feed path exists; this deployment's feed state unproven; synthetic labelled |
| 4 | **Trading Signals** (431 ln) | signal list, both-scope reasoning | `app/strategies/*` (7 specs), `scoring.py` (650 ln) | `/api/signals`, `/api/analysis/scan` | **V** — deterministic; no execution authority |
| 5 | **Strategy Center** (205 ln) | catalogue, parameter docs | `app/strategies/registry.py` (`ParameterSpec` bounds/coercion), `builtins.py` | `/api/strategies`, `/api/strategies/{key}` | **V** — 7 registered strategies, typed and bounded |
| 6 | **Automated Trading** (911 ln) | connect, cycle, ticket, halt/release, readiness | `app/execution/autotrade.py` (458 ln), `engine.py`, `scheduler.py` | `/api/autotrader/{connect,cycle,ticket,close,halt,release,protect,reconcile}` | **V (code) / IUV (live)** — inert without `CTRADER_DEMO_AUTOTRADE_ENABLED` |
| 7 | **Execution Centre** (559 ln) | lifecycle events, executions, permission matrix | `app/execution/events.py` (538 ln), `tracker.py` (589 ln) | `/executions`, `/performance`, `/trade-history`, `/reconcile`, `/brokers/health` | **V** — stage-by-stage audit rows |
| 8 | **Trade Terminal** (421 ln) | tick sandbox: quote, size, tick, reset | `app/paper/` (ledger 518, adapter 452, service 635) | `/api/paper/{account,positions,trades,tick,reset,performance}` | **MOCK** by design; one ledger per account (migration 0021) |
| 9 | **Broker Connections** (721 ln) | accounts vs routing vs adapters, ordered by ownership | `app/broker/*`, `app/execution/account_sessions.py` | `/brokers/health`, `/api/connections/*`, `/api/mt5/*`, `/api/ctrader/*` | **V** — env-owned sessions disclosed separately from operator accounts |
| 10 | **Accounts** (773 ln) | registry, credentials, live authorisation, engine binding | `app/accounts/service.py` (1,871 ln), `credentials/cipher.py` | `/api/accounts/*` (23 handlers) | **V** — Fernet-encrypted credentials, per-account modes |
| 11 | **Risk Management** (304 ln) | limits, per-account state, exposure, halt/release | `app/risk/*` (7 modules) | `/api/risk/{account_id}/{risk-state,exposure,risk-halt,risk-release}` | **V** — enforced in `evaluate_signal`, not merely displayed |
| 12 | **Trade History** | in Execution Centre + Logs | `execution_records`, `execution_events`, `tracked_positions`, paper trades | `/api/autotrader/trade-history`, `/api/paper/trades` | **V** — durable ledger; broker deal list for cTrader |
| 13 | **Configuration** (17 tabs) | layered settings, preview, revisions, rollback | `app/runtime_config/*`, `app/config_registry/service.py` (705 ln) | `/api/settings/*`, `/api/config/*` | **V** runtime (7 rows); **PART** scoped registry (0 entries in use) |
| 14 | **Telegram** | token/chat config, detect chat id, test | `app/telegram/*`, `notifications.py` (26 events) | `/api/telegram/*`, `/api/notifications/*` | **V** — write-only token, admin second recipient, `partial` delivery |
| 15 | **Dashboard / Analytics** (847 + 280 ln) | money tiles by scope, charts, RSI pane, provenance chips | `app/execution/performance.py`, `app/analytics/` | `/api/autotrader/performance`, `/api/analytics/performance` | **V** — provenance chips prevent invented totals |

Also present: backtesting (`app/backtest/engine.py` 356 ln, `sweep.py` 911 ln —
walk-forward, sweep, scoring), engine fleet (`app/engines/*`, 12 modules incl.
`supervisor.py` 767 ln), auth (`app/auth/service.py` 1,574 ln), observability
(4 modules), deployment secrets (`app/deployment/env_secrets.py`, atomic env writer
with timestamped backups).

**Real vs synthetic data, stated plainly.**

* Candles come from `MARKET_DATA_PROVIDER` ∈ `{synthetic, ctrader}`
  (`app/config.py:266`). Synthetic bars are deterministic from a fixed epoch
  (`app/market_data/synthetic.py:88`) and **labelled** in every payload
  (`data_source`, `is_synthetic`).
* With `MT5_SIMULATED=true` / `CTRADER_EXECUTION_SIMULATED=true` the adapters are
  in-memory. **This deployment has both false**, so the honest label is "real
  transport, unverified in this session".
* The paper ledger is a real simulator with real accounting (bid/ask fills, spread,
  commission), not a placeholder.


---

## 5. Backend architecture assessment

**Shape.** One FastAPI process (`app/main.py:create_app`, 371 ln) with 21 routers, a
middleware stack, and in-process services. There is no message bus, no task queue and
no separate worker process in production mode by default. Trading loops run inside
the API process as supervisor-managed threads (`app/engines/supervisor.py:62-70`,
`_Running(worker, stop, thread)`) or as spawned processes
(`process.py`, `ENGINE_PROCESS_MODE`).

Middleware order (`app/main.py`, `app/security.py:438`):

| # | Middleware | Enforces | Evidence |
|---|---|---|---|
| 1 | `SafetyMiddleware` | refuses any path matching `(orders?\|execute\|execution\|live\|withdraw\|deposit\|funding\|transfer)` with `403 EXECUTION_UNAVAILABLE`; stamps `X-MtaaGrid-Mode`, `X-Execution: disabled` | `app/api/middleware.py:16-37` |
| 2 | `RequestContextMiddleware` | request id, timing, structured access log | `app/security.py:117-164` |
| 3 | `AuthenticationMiddleware` | API key **or** bearer token; role gate (`viewer` reads only) | `app/security.py:165-256` |
| 4 | `RateLimitMiddleware` | fixed window, writes cost ¼ of reads | `app/security.py:270-322` |
| 5 | `BodySizeLimitMiddleware` | declared and streamed body caps | `app/security.py:325-386` |
| 6 | `SecurityHeadersMiddleware` | HSTS/CSP-ish headers | `app/security.py:410-437` |
| 7 | `CORSMiddleware` (conditional) | explicit origins; wildcard refused outside development | `app/security.py:446-452`, `app/config.py:991` |

**Layer map as actually implemented:**

```
api/            routes_*.py (163 handlers)      — validation only, no business logic
services/       analysis, command centre        — read-side composition
strategies/     7 specs + scoring               — deterministic signal generation
indicators/     9 indicator families            — pure functions
risk/           gate, sizing, exposure, state   — deterministic policy (no I/O beyond DB)
execution/      engine, account_engine, tracker, control, events, authorisation, readiness
engines/        supervisor, worker, factory, wiring, policies, processes
broker/         base + mt5* + ctrader*          — BrokerAdapter implementations
market_data/    service, providers, quality, storage, quotes, instruments, synthetic
accounts/       service, session_service        — registry + lifecycle
auth/           service                         — tokens, sessions, devices, Telegram 2FA
observability/  logging, metrics, store, notifications
```

**Coupling findings (evidence-based):**

* **Good:** the execution engine knows only `BrokerAdapter` (`app/broker/base.py`), so
  broker-independent routing is real, not aspirational. Strategy selection goes
  through a registry (`app/strategies/registry.py`), so no call site hardcodes a
  strategy key.
* **Good:** one risk gate, shared by the research path and the per-account path
  (`app/risk/gate.py:120` used by `app/execution/engine.py:1012` and
  `app/execution/account_engine.py:228`), with per-account sizer/pip-value hooks.
* **Weak:** `ExecutionEngine` (1,748 ln) is simultaneously the risk caller, the
  idempotency owner, the lifecycle logger, the position manager and the reconciler.
  There is no seam where a supervisor could sit between *decision* and *submission* —
  which is exactly the seam a multi-agent architecture needs (P0-4).
* **Weak:** protective policies are duplicated in two places with different code:
  `app/engines/policies.py:evaluate_policies` (engine-level circuit breakers) and the
  checks inside `app/risk/gate.py` (per-signal). They agree today by construction of
  their inputs, but they are two implementations of overlapping rules.
* **Weak:** `routes_autotrader.py` (1,487 ln) holds business logic that belongs in
  `execution/`, including readiness composition and response shaping.

---

## 6. Frontend architecture assessment

**Shape.** React 19 + Vite 6 SPA, 48 files, 19 pages, one API wrapper. Navigation comes
from a single `NAV_ITEMS` list grouped into eight sections, feeding the sidebar, the
phone drawer, the ⌘K palette and PWA shortcuts (`frontend/src/App.jsx:127-178`).
A shared `ui.jsx` provides `Card`, `Badge`, `Drawer`, `Modal`, `StatTile`, `UsageBar`
with focus traps and ARIA roles.

| Aspect | Assessment | Evidence |
|---|---|---|
| Data access | single wrapper, typed errors, `401 → AuthRequiredError`, bearer + API key | `frontend/src/lib/api.js` |
| Provenance | figures carry `SERVER`/`BROKER`/`LEDGER`/`SIMULATED`/`POLICY`/`NO SESSION` chips; a missing reading renders as *unknown*, never `0` | `components/ui.jsx` (`StatTile.source`, `UsageBar`), `App.jsx:184-203` |
| Honesty tests | static assertions that pages read `/api/status` posture and never repeat retired claims | `tests/test_console_live_copy.py`, `test_console_data_provenance.py` |
| Render verification | headless Chrome renders the built bundle across pages, failing on any uncaught exception; **skips loudly** when node/Chrome/dist is absent | `tests/test_console_smoke.py:1-30` |
| Accessibility | ⌘K palette uses `role="combobox"`/`listbox`, `aria-activedescendant`, focus return | `components/CommandPalette.jsx` |
| Weakness | **no JS test runner** — behaviour is asserted by string-matching source files | §15 |
| Weakness | the ⌘K palette deliberately cannot change trading state (correct), so every control action is page-local, not centralised | `CommandPalette.jsx` docstring |
| Weakness | three pages still hardcode safety copy instead of quoting the server (P0-3) | `panels.jsx:221-242`, `SettingsCentre.jsx:312` |

**Frontend safety posture.** No page imports an execution primitive directly; every
action goes through `lib/api.js` → an HTTP route → server-side gate. That is the right
direction of authority, and the constitution states it explicitly (Article 1.2).


---

## 7. Database architecture assessment

**27 tables** (`app/db/models.py`), **21 migrations** (linear, head `0021`). The schema
already supports most of the multi-account/multi-engine target:

| Concern | Tables | Assessment |
|---|---|---|
| Market data | `candles` (`uq_candle_bar`) | V — one bar per symbol/timeframe/timestamp |
| Research | `signals`, `backtest_runs`, `backtest_trades` | V |
| Paper | `paper_accounts` (nullable unique `trading_account_id`), `paper_positions`, `paper_trades` | V — **one ledger per account** (migration 0021) |
| Execution ledger | `execution_records` (`uq_execution_order` on `broker`+`client_order_id`), `execution_events`, `tracked_positions` | V — idempotency is a DB constraint, not a memory set |
| Risk state | `account_daily_state` (`uq_account_daily`), `broker_daily_state`, `broker_equity_snapshots` | V — daily/weekly/monthly baselines persist |
| Control | `execution_control` (`uq_execution_control_scope`) | V — durable kill switch + daily counter, global and per-account |
| Configuration | `app_settings`, `settings_audit`, `configuration_entries`, `configuration_revisions` | V runtime (7 rows); **scoped registry unused** (0/0) |
| Accounts | `trading_accounts`, `account_credentials` (1:1), `broker_connections` | V — encrypted blobs, per-account modes, live-authorisation columns |
| Engines | `trading_engine_records` (`uq_engine_account`) | V — one engine per account, own symbols/timeframes/strategy |
| Auth | `users`, `auth_sessions`, `device_registrations`, `auth_verifications` | V — sessions/devices revocable, tokens hashed |
| Observability | `notification_events` | V — 1,833 rows; severity, delivery status, scrubbed fields |

**Structural findings:**

1. **Multi-account is first class.** `trading_accounts.owner_scope` partitions
   operator-owned rows from deployment-owned ones, and every execution row carries a
   broker + client order id, so two accounts cannot collide
   (`app/accounts/service.py:1796-1860`, migration `0021`).
2. **Multi-engine is first class.** `uq_engine_account` enforces one engine per
   account; independent symbols/timeframes/strategy per engine
   (`app/engines/service.py`).
3. **No cross-account aggregate table.** No portfolio/exposure roll-up, no correlation
   store, no "account group" concept. A PORTFOLIO GUARD has nowhere to persist an
   aggregate decision (P1-3).
4. **No audit-chain columns.** `execution_events` and `settings_audit` have no
   `prev_hash`/`digest`/signature; integrity is DB-level only (P1-2).
5. **No agent/decision tables.** Nothing records "SCOUT proposed / ANALYST concluded /
   SKEPTIC vetoed" as rows. Existing lifecycle stages
   (`signal, submission, risk, authorisation, acknowledgement, position,
   reconciliation` — `app/execution/events.py`) describe a *submission*, not a
   *decision*.
6. **SQLite fallback is the default** (`sqlite:///./mtaagrid_auto.db`,
   `app/config.py:155`); a real deployment must set `DATABASE_URL`, which the config
   validates outside development (`app/config.py:975-978`).


---

## 8. MT5 integration assessment

| Capability | Status | Evidence |
|---|---|---|
| Connection lifecycle | **V** (3 backends) | `mt5_connection.py` (695 ln), `mt5.py:969-1000` |
| Backend selection | simulated (default) / HTTP bridge / native Windows package | `mt5.py:659-700,969-975` |
| Authentication | login/password/server via the terminal; bridge uses bearer token | `mt5_connection.py`, `bridge/mt5_bridge/app.py:107` |
| Account discovery / info | **V** — masked id, balance, equity, margin | `mt5_account.py` (693 ln) |
| Demo / live isolation | **V** — `MT5_ENVIRONMENT ∈ {demo, live, unset}`; `unset` opens nothing; live needs `MT5_LIVE_TRADING_ENABLED` **and** the AM-1 conjunction **and** the account's own authorisation | `config.py:337-355`, `mt5_connection.py` (`refusal`) |
| Market data (candles/quotes) | **V** simulated / **IUV** bridge+native | `mt5.py`; `docs/BROKER_ADAPTER_STATUS.md` §3 |
| Symbol mapping | **V** — suffix handling + explicit map | `engines/factory.py:40-62`, `mt5_symbol_suffix` |
| Order validation | **V** — volume grid, min stop distance, digits | `mt5.py` (`instrument`, `normalise_*`) |
| Order submission (market) | **V (code)** / **IUV (live)** | `mt5.py` `submit_market_order` |
| Order modify / cancel / close | **V** | `mt5.py` (~line 452 region) |
| Partial fills | **modelled** (`OrderStatus.PARTIAL`, `filled_volume`), not proven live | `broker/models.py:111-127` |
| Reconciliation | **V** — broker positions vs ledger | `execution/engine.py:1632-1748` |
| Reconnection | **V** at backend level; **no automatic re-login loop** | `docs/BROKER_ADAPTER_STATUS.md` §1 |
| Health vocabulary | `connected`, `simulated`, `bridge_unreachable`, … | `mt5.py:1035-1096` |

**Verdict.** MT5 is a **real implementation with a simulated default**. This deployment
selects the real path (`MT5_SIMULATED=false`, `MT5_ENVIRONMENT=demo`), but no MT5
session was verified in this audit, and the native backend is Windows-only — on this
Linux host the operative real path is the HTTP bridge to a Windows terminal. That bridge
exists in-tree (`bridge/mt5_bridge/`, 11 modules: token-authenticated, per-account
sessions, with "a live session needs an authorisation claim" enforced at
`accounts.py:105-121`).

---

## 9. cTrader integration assessment

| Capability | Status | Evidence |
|---|---|---|
| Open API implementation | **V** — JSON over WebSocket (5036) and Protobuf (5035) | `ctrader_ws_transport.py` (425 ln), `ctrader_protocol.py` (443 ln) |
| OAuth | **V** — authorisation URL, code exchange, refresh, expiry maths | `ctrader_oauth.py` (2,628,000 s access-token lifetime) |
| Token handling | **V** — access + refresh, stored encrypted, write-only in console | `routes_ctrader_oauth.py`, `deployment/env_secrets.py` |
| Account discovery | **V** — `ProtoOATraderRes` (2121), asset list (2112) | `ctrader_execution_transport.py:16-20` |
| Demo / live isolation | **V** — `CTRADER_IS_DEMO` + host + live conjunction must agree in both directions | `config.py:890-900`, `app/safety.py` |
| Market data subscriptions | **V** — read-only trendbars + spot quotes (`read_only=True`) | `ctrader_session.py` (1,002 ln), `market_data/quotes.py` |
| Symbol mapping | **V** — `CTRADER_SYMBOL_IDS`, suffix, live resolution via 2114/2116 | `config.py:301-305`, `ctrader_execution_transport.py:19-21` |
| Positions / pending orders | **V** — `ProtoOAReconcileReq` (2124) | `ctrader_execution_transport.py:25` |
| **Order submission** | **V (code)** — `ProtoOANewOrderReq` (2106) encode + send | `ctrader_orders.py:259`, `ctrader_execution_transport.py:23,1003-1030` |
| Modify SL/TP, close, cancel | **V (code)** — 2110, 2111, 2108 | `ctrader_orders.py:308-360` |
| Execution events | **V** — `ProtoOAExecutionEvent` decode incl. side/status mapping | `ctrader_orders.py:368-443` |
| Deal history | **V** — `ProtoOADealListReq` (2133), documented as verified against the EGM demo | `ctrader_orders.py:482-570` |
| Partial fills | **modelled**, not proven live | `broker/models.py:111-127` |
| Token refresh / recovery | **V** — refresh helper + 8 s heartbeat; an ambiguous order failure is **never retried** | `ctrader_oauth.py`, `config.py:297-299,369` |
| Read-only guarantee | **V** — `_refuse_if_read_only()` guards every mutating call | `ctrader_execution_transport.py:994-1030` |

**Verdict.** cTrader is the stronger and more honest integration: the read-only/orders
split is enforced by the transport, not by caller discipline. This deployment runs it
with `CTRADER_EXECUTION_SIMULATED=false`, `CTRADER_TRANSPORT_ENABLED=true`,
`BROKER_ROUTING=ctrader_only` — a real orders-scope transport is configured.

**Not proven:** no live or demo fill was executed during this audit (the audit forbids
it). Everything above is static verification plus the repository's own 11
`tests/test_ctrader_*.py` files.


---

## 10. Multi-engine and multi-account readiness

| Target capability | Status | Evidence |
|---|---|---|
| Multiple independent trading engines | **V** | `trading_engine_records` + `uq_engine_account`; `EngineSupervisor` runs one thread or process per engine (`supervisor.py:70-107,471-527`) |
| Multiple strategies | **V** | 7 registered specs (`strategies/builtins.py`, `registry.py`); per-account `strategy_key` |
| Multiple MT5 accounts | **PART** — registry supports N rows; the connection layer keys sessions by account id | `routes_mt5.py:207-272`, `accounts/session_service.py` (667 ln) |
| Multiple cTrader accounts | **PART** — same shape; each account stores its own OAuth token | `routes_accounts.py:250-269`, `account_credentials` |
| Separate demo accounts | **V** | `environment` column + per-account session |
| Separate live accounts | **V** (structure) — a live session additionally needs that account's own authorisation | `accounts/service.py:1528-1660`, `mt5_connection.py` |
| Independent engine configuration | **V** — per-engine symbols/timeframes/strategy; precedence `global → broker → account → engine → strategy` (`config_registry/service.py:185-233`) | **0 entries** in the live DB, so inert in practice (P2-3) |
| Independent execution states | **V** — kill switch per account scope + global scope | `account_engine.py:151-189` |
| Shared intelligence services | **V** — indicators/analysis are stateless | `app/indicators/`, `services/analysis.py` |
| Shared portfolio governance | **MISSING** — nothing aggregates across accounts | §12, P1-3 |
| Account-specific risk limits | **PART** — scoping exists (`config_registry` + `account_daily_state.policy_state`) but the registry is unused live, so limits are deployment-wide in practice | `factory.py:67-106`, `risk/account_state.py:150-192` |

**Cross-account leakage and collision analysis (static):**

* *Ledger collision:* prevented — `uq_execution_order` on `(broker, client_order_id)`,
  and the deterministic client id includes the account id.
* *Credential bleed:* prevented — `account_credentials` is 1:1 with `trading_accounts`,
  each row Fernet-encrypted (`credentials/cipher.py`).
* *Adapter bleed:* prevented — `account_sessions.resolve(broker, account_id)` refuses
  `ACCOUNT_AMBIGUOUS` when two eligible accounts exist and none is named.
* *Configuration bleed:* **possible in principle.** `scoped_settings()` swallows any
  registry error and falls back to deployment values with only a log line
  (`factory.py:98-106`); the console can then show scoped limits while the engine uses
  deployment ones.
* *Portfolio bleed:* **present by omission.** Two engines on two demo accounts can each
  open 1% risk on correlated EURUSD/GBPUSD trades; nothing sees the combined 2%+.


---

## 11. Multi-agent architecture readiness (A–I)

For each target agent: does the existing code support the *responsibility*, and does it
already enforce the *restriction*?

### A. SCOUT — market discovery · **PARTIAL (~30%)**

| Responsibility | Today | Evidence |
|---|---|---|
| Monitor configured instruments | **V** — 8 instruments incl. XAUUSD, per-engine symbols | `market_data/instruments.py` |
| Detect unusual volatility | **PART** — ATR/ADX computed; no scanning loop | `app/indicators/` |
| Detect volume anomalies | **MISS** — volume stored, never scored | `candles.volume` |
| Monitor spreads | **V** — `max_spread_pips` gate + live quote spread | `gate.py`, `quotes.py` |
| Identify market sessions | **V** — `session_allows()` + `SessionSettings` | `runtime_config/service.py` |
| Detect opportunities | **V** — `POST /api/analysis/scan` | `routes_research.py:40-92` |
| Monitor economic events | **MISSING entirely** — no provider, table or route | `CalendarPage.jsx:30` discloses it |
| *Cannot approve or execute* | **already true** — analysis imports no execution code | `services/analysis.py`, `ai/explainer.py` |

### B. ANALYST — strategy evaluation · **IMPLEMENTED (~75%)**

| Responsibility | Today | Evidence |
|---|---|---|
| Apply configured strategies | **V** | `strategies/registry.py`, `factory.build_strategy` |
| Evaluate indicators | **V** — 9 families | `app/indicators/` |
| Price action / structure | **PART** — pullback, cross, squeeze; no swing/structure model | `ema_trend.py`, `hybrid_regime.py` |
| Entry conditions | **V** — `TradeSignal` (entry/stop/target) | `strategies/base.py` |
| SL/TP conditions | **V** — ATR stop, R-multiple target | strategy specs |
| Supporting evidence | **V** — `signal.reasons` written into events | `engine.py:900-920` |
| Invalidation conditions | **PART** — stops exist; no explicit invalidation record | — |
| *Cannot approve its own trade* | **true today, for the wrong reason** — no separate approver exists to be independent from | — |

**Evolution path.** The `Strategy` interface + registry is the right seam. ANALYST should
emit a **proposal document** (validated JSON) rather than a live `TradeSignal` object, so
another process can evaluate it without importing strategy code.

### C. SKEPTIC — independent challenge · **MISSING (0%)**

No second evaluator, no contradiction detector, no veto artefact, no place to record one.
The nearest existing thing is a risk-gate rejection — a *quantitative limit*, not an
*evidentiary challenge*.

**The audit's specific question** — can independent decision-making exist without letting
ANALYST and SKEPTIC share an uncontrolled approval authority? **Yes.** Approval is already
centralised outside the strategy layer (`risk/gate.py`, `execution/authorisation.py`). The
design constraint: a veto must be a **record** (reason codes + evidence references) that a
SUPERVISOR *reads*, never a mutable flag both agents can write.

### D. DATA GUARD — market-data integrity · **PARTIAL (~60%)**

| Responsibility | Today | Evidence |
|---|---|---|
| Validate timestamps | **V** — UTC normalisation, bar flooring | `market_data/quality.py:34-46` |
| Detect stale quotes | **V** — `QUOTE_FRESH`, `DATA_STALE` | `gate.py`, `engines/policies.py:160-176` |
| Detect missing candles | **V** — `find_missing` + `DATA_GAPS` | `quality.py:122-136` |
| Detect duplicate ticks | **V** — `find_duplicates`, `uq_candle_bar` | `quality.py:86-90`, `models.py:37` |
| Validate bid/ask consistency | **PART** — non-negative spread only; no cross-feed check | `broker/models.py` |
| Validate spread calculation | **V** — pip-normalised per instrument | `instruments.py`, `quotes.py` |
| Detect unavailable instruments | **V** — `INSTRUMENT_SUPPORTED`, `NO_MARKET_DATA` | `gate.py`, `paper/adapter.py` |
| Detect session inconsistencies | **PART** — weekend/session filters only | `policies.py` |
| Cross-check MT5 vs cTrader prices | **MISS** — no comparative validator | — |

**Gap that matters:** validation is *distributed* (candle quality module, gate freshness
checks, engine circuit breakers). Three components can disagree and nothing adjudicates; a
DATA GUARD must own a single `DataVerdict`.


### E. RISK — capital protection · **IMPLEMENTED (~90%)**

Deterministic, pure Python, cannot increase budget — `size_position` returns `valid=False`
rather than a larger size, and `evaluate_signal` can only add failures. Structural caveat:
RISK lives *inside* the execution object, so "RISK approved" is not an artefact anyone else
can verify (§17).

### F. PORTFOLIO GUARD — aggregate exposure · **MISSING (~10%)**

Per-account exposure is real and enforced (`risk/exposure.py:compute_exposure` +
`project_order` at `account_engine.py:275-300`). **Nothing aggregates** across accounts,
engines or correlated pairs. A second engine can double platform risk invisibly — the
largest *functional* gap for the target architecture.

### G. SUPERVISOR — trading governance · **PARTIAL (~35%)**

| Responsibility | Today | Evidence |
|---|---|---|
| Coordinate cycles | **PART** — per-engine loop + `run_cycle` | `supervisor.py`, `autotrade.py:49` |
| Enforce approval sequence | **MISS** — no sequence exists to enforce | — |
| Validate agent responses | **MISS** — no agents | — |
| Handle timeouts | **PART** — heartbeat/process timeouts only | `engines/process.py` |
| Prevent duplicate cycles | **V** — one thread/process per engine | `supervisor.py:471-527` |
| Prevent duplicate orders | **V** — DB-level idempotency | `execution/state.py:212-341` |
| Enforce account permissions | **V** — `account_sessions.resolve` + authorisation | `account_sessions.py` |
| Enforce demo/live isolation | **V** — per-account environment checks | `config.py:890`, `engine.py` |
| Stop on service failure | **V** — fail-closed control store, `DAILY_STATE_UNAVAILABLE` refusal | `engine.py:326-355,995-1010` |

### H. EXECUTOR — broker execution · **IMPLEMENTED (~85%)**

Routes an instruction to the right adapter, validates identity and instrument, handles
rejection, records acknowledgement, reconciles. **It cannot invent parameters** — the order
is built from the broker's own quote plus the signal's *distances*
(`engine.py:996-1010`). Missing piece: it does not *verify* an authorisation, it *is* the
authorisation.

### I. LOGGER — immutable audit trail · **PARTIAL (~40%)**

Durable, stage-tagged events (13 rows live) and a 113-row settings audit. But it is not
tamper-evident (no chain), not blocking on failure (P1-1), and it records *submission*
stages rather than *decision* stages — there is no "who decided, on what evidence, with what
challenge" row, which is exactly what a multi-agent audit trail must contain.

---

## 12. Risk and portfolio governance assessment

**Per-trade risk (deterministic, verified).**

```
evaluate_signal(signal, RiskContext)  ->  RiskDecision(approved, codes, reasons, checks, sizing)
```
`app/risk/gate.py:120-351`. Every check is a pure comparison; `checks` is a dict of ~30
booleans persisted into `execution_events.detail` on approval and into
`notification_events` on rejection (`engine.py:1012-1040`). Sizing budgets stop distance
**plus spread plus commission** before choosing lots (`gate.py:295-330`), so a stop-out
cannot silently exceed the per-trade budget.

**Account-level state (durable).** `account_daily_state` holds opening balance, realised
P&L, realised-exposure baselines, trades today, peak equity and `policy_state`
(`risk/account_state.py:77-151`). Week-to-date, month-to-date and consecutive-loss figures
come from `PositionTracker` (`execution/tracker.py:393-500`). If the baseline cannot be
reconciled, submission is refused with `DAILY_STATE_UNAVAILABLE`
(`engine.py:995-1010`) — fail closed, correctly.

**Exposure caps (per account).** `max_gross_exposure_pct`, `max_symbol_exposure_pct`,
`max_currency_exposure_pct` are computed from that adapter's positions and a projected
order (`risk/exposure.py:146-290`), enforced as a hard, separate gate
(`account_engine.py:275-300`). `max_positions_per_currency` adds a concentration check.

**What is missing, precisely:**

1. **Aggregate exposure across accounts/engines** — no component reads positions from two
   accounts. `compute_exposure` is called with `self.adapter.positions()` — *one* adapter.
2. **Correlation-aware limits** — EURUSD + GBPUSD both long USD-short are treated as two
   independent 1% risks.
3. **Strategy-level and engine-level exposure attribution** — `execution_records` carries
   mode and broker but no strategy/engine breakdown for aggregate limits.
4. **A portfolio decision artefact** — nothing can answer "was this order authorised
   against the *platform's* exposure, not just this account's?"
5. **Risk-limit change provenance at the account level** — `settings_audit` covers runtime
   settings; scoped registry revisions would cover per-account, but that registry is unused
   live.


---

## 13. Frontend configuration assessment

The requirement: an operator configures the platform from the frontend, without editing
source or `.env`. Assessed against six criteria — **UI** (present in the console),
**DB** (persisted), **VAL** (server-validated), **APP** (actually applied by a service),
**AUD** (auditable), **PROT** (protected against unauthorised change).

Runtime settings live in `app_settings` (7 rows live) and are applied to the live
`Settings` object at boot and on write (`runtime_config/service.py`, `main.py:60-75`).

| Setting | UI | DB | VAL | APP | AUD | PROT | Notes |
|---|---|---|---|---|---|---|---|
| Trading mode | read-only | ✗ (env) | ✓ | ✓ label only | ✓ in `/api/status` | ✓ | **Not a gate** (P0-2). No browser control exists, by design (Article 1.2) |
| Broker connections | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | `routes_connections.py`, OAuth panels |
| Demo/live account selection | ✓ at registration | ✓ | ✓ | ✓ | ✓ | ✓ | `environment` fixed after creation; live needs separate authorisation |
| Trading engines | ✓ (fleet page, bulk) | ✓ | ✓ | ✓ | ✓ | ✓ | `routes_engines.py` |
| Strategies | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | per-account `strategy_key` + typed parameters |
| Symbols | ✓ per engine/account | ✓ | ✓ | ✓ | ✓ | ✓ | but the *global* `SYMBOLS` list is env-only |
| Timeframes | ✓ per engine | ✓ | ✓ | ✓ | ✓ | ✓ | global `TIMEFRAMES` env-only |
| Indicators | ✓ (strategy params) | ✓ | ✓ (`ParameterSpec` bounds) | ✓ | ✓ | ✓ | 7 strategies × typed params |
| Risk per trade | ✓ | ✓ | ✓ (min/max) | ✓ | ✓ | ✓ | `risk.risk_per_trade_pct` |
| Daily loss limit | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | |
| Max drawdown | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | peak-equity breaker |
| Max open positions | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | plus per symbol/currency |
| Currency exposure | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | `max_currency_exposure_pct` |
| Agent settings | n/a | n/a | n/a | n/a | n/a | n/a | **no agents exist** |
| Agent timeouts | n/a | n/a | n/a | n/a | n/a | n/a | **no agents exist** |
| Trading schedules | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | `sessions` section + `session_allows()` |
| Execution permissions | ✓ (pause + posture) | ✓ | ✓ | ✓ | ✓ | ✓ | `restrictions.paused`; **conditions 1–7 are deliberately not editable** (Article 3.7 / AM-3) |
| Notifications | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 8 events + admin chat + `deliver_all` |
| API integrations | ✓ Telegram/OAuth | ✓ | ✓ | ✓ | ✓ | ✓ | deployment-secret allowlist (9 keys) |
| Emergency stop | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 3 independent: global kill switch, per-account risk halt, fleet `emergency-stop` |

**Secrets vs operational configuration.** The boundary is correct and enforced:

* `POST /api/deployment/secrets` accepts only a 9-key allowlist; `GET` returns
  `configured`, a 12-char fingerprint and `****last4` — never a value
  (`app/deployment/env_secrets.py`, `routes_deployment.py:238-330`).
* The seven live-money conditions + four bootstrap roots
  (`API_KEY`, `AUTH_JWT_SECRET`, `CREDENTIAL_ENCRYPTION_KEY`, `DATABASE_URL`) are refused
  **by name** with a rendered reason (Article 3.7, AM-3).
* Account credentials are write-only through the API and encrypted at rest.

**Settings that still require code or `.env` edits (the honest list):**

1. `TRADING_MODE`, `APP_ENV`, `LIVE_TRADING_ENABLED`, `EXECUTION_LAYER_ENABLED`,
   `EXECUTION_ENVIRONMENT`, `LIVE_TRADING_ACKNOWLEDGEMENT`, `EXECUTION_ENABLED` — the
   live conjunction, deliberately out of browser reach.
2. `SYMBOLS`, `TIMEFRAMES`, `DEFAULT_SYMBOL`, `DEFAULT_TIMEFRAME` — deployment-level
   universe (per-engine universes *are* editable).
3. `DATABASE_URL`, `API_KEY`, `AUTH_JWT_SECRET`, `CREDENTIAL_ENCRYPTION_KEY` — bootstrap
   roots.
4. `MT5_SIMULATED`, `MT5_ENVIRONMENT`, `CTRADER_EXECUTION_SIMULATED`, `BROKER_ROUTING`
   — transport identity (MT5 transport *is* editable through the allowlisted writer,
   but routing mode is not).
5. `ENGINE_PROCESS_MODE`, `ENGINE_*` tuning knobs.

Items 1 and 3 are correct design. Item 2 and parts of item 4 are friction an operator will
feel, and are candidates for a future scoped settings surface — **not** for the live
conjunction.


---

## 14. Security assessment

| Area | Assessment | Evidence |
|---|---|---|
| Authentication | **Strong.** API key (constant-time) **or** bearer token verified against the DB every request, so a revoked session/device fails immediately and a demoted role fails `TOKEN_STALE` | `security.py:165-256`, `auth/service.py:1527-1567` |
| Authorisation | **Good.** `viewer` read-only, `operator`/`admin` write; role check in middleware, not in routes | `security.py:258-268` |
| Session handling | **Strong.** `auth_sessions` revocation, `device_registrations`, hashed codes, Telegram as second factor | `auth/service.py:84-90,1102` |
| API security | **Good.** Forbidden-path middleware, body-size cap (declared + streamed), security headers, CORS wildcard refused outside development | `api/middleware.py`, `security.py:325-452`, `config.py:991` |
| Secret storage | **Strong.** Fernet-encrypted credentials; no GET returns a value; write-only env allowlist with fingerprints | `credentials/cipher.py`, `deployment/env_secrets.py` |
| Credential exposure | **Good.** Log redaction, event-field scrubbing, credential writes announce field names and last-four only | `observability/logging.py:22-27`, `store.py:106-130` |
| Input validation | **Good.** Pydantic per route; strategy parameters coerced within declared bounds | `api/schemas.py`, `strategies/registry.py:88-145` |
| SQL injection | **Low.** SQLAlchemy ORM with bound parameters; raw `text()` used only for connectivity/schema checks | `db/bootstrap.py`, `main.py` |
| WebSocket security | **n/a server-side** — no server WS endpoints; the only WS is an outbound authenticated cTrader client | `broker/ctrader_ws_transport.py` |
| CSRF | **Not applicable** in the classic sense: header-based bearer/API-key auth, no cookie session, so no ambient authority to forge | `frontend/src/lib/api.js` |
| Rate limiting | **Present but process-local** (in-memory deque; reset on restart, not shared across workers) | `security.py:270-322` |
| Audit-log integrity | **Weak** — no hash/chain/signature; a DB writer can edit rows undetected (P1-2) | `execution/events.py`, `store.py` |
| Database access | **Good.** App credentials only; prod compose publishes no DB port | `docker-compose.prod.yml:27-38` |
| Broker credential isolation | **Strong.** Per-account credentials and per-account sessions | `accounts/session_service.py`, `execution/account_sessions.py` |
| Account permission boundaries | **Strong.** `live_authorisation_state`, `execution_mode`, `environment`, verification states per account | `models.py:592-680`, `accounts/service.py:1528-1660` |

**New security findings from this audit:**

| ID | Finding | Severity |
|---|---|---|
| SEC-1 | `factory.scoped_settings` swallows registry errors and silently falls back to deployment values (`factory.py:98-106`), so an engine can trade with *wider* limits than the console displays. A silent widening of a risk budget is security-relevant. | High |
| SEC-2 | Rate limiting is enabled (`RATE_LIMIT_ENABLED=true`, required outside development — `config.py:969`) but **process-local**: an in-memory `deque` keyed by client, reset by restart and not shared across workers. The code documents the Redis requirement; nothing enforces a single-worker deployment. | Medium |
| SEC-3 | The console renders a hardcoded "live is LOCKED" claim beside the server's true live posture (P0-3). This is a **misdirection defect**: it trains the operator to stop looking at the real gate. | High |
| SEC-4 | `.env` holds the live conjunction *and* real transports while `TRADING_MODE=paper`, and startup logs "live trading disabled" from the mode string (`main.py:96-101`) — **false for this deployment**. No warning names the contradiction. | High |
| SEC-5 | *(withdrawn — verified as implemented.)* `SecurityHeadersMiddleware` sets `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, both COOP/CORP and a `Content-Security-Policy` that is **strict for the console** (`script-src 'self'`, no `unsafe-inline`) and laxer only for the legacy dashboard (`_CSP` vs `_CSP_STRICT`, `app/security.py:391-435`). Outside development, config validation *requires* `SECURITY_HEADERS_ENABLED=true` and `RATE_LIMIT_ENABLED=true` (`app/config.py:965-975`). Recorded here because an audit must report what it corrected in itself. | none |


**The audit brief's safety list, measured statically with the code path named:**

| Requirement | Verdict | Evidence |
|---|---|---|
| Live trading disabled ⇒ no live orders | **PREMISE FALSE here** (`LIVE_TRADING_ENABLED=true`). The gate itself works — `authorisation.require()` raises — but the starting assumption does not hold | `authorisation.py`, §0.2 |
| Paper mode cannot route to a live account | **FALSE as a property**: `TRADING_MODE` is read by no execution path (P0-2) | `grep -rn trading_mode app/execution app/engines app/broker` |
| Demo and live credentials cannot be confused | **TRUE** — per-account `environment`; host and declaration must agree in both directions | `config.py:890-900`, `safety.py` |
| Missing market data blocks trading | **TRUE** — `NO_MARKET_DATA`, `INSTRUMENT_SUPPORTED`, `SAFE_MODE` | `gate.py`, `paper/adapter.py` |
| Stale data blocks trading | **TRUE** — `QUOTE_FRESH`, `DATA_STALE`, `DATA_GAPS` | `gate.py`, `policies.py` |
| Risk rejection blocks trading | **TRUE** — `RiskLimitBreached`, reservation rejected, no broker call | `engine.py:1012-1040` |
| Portfolio rejection blocks trading | **PARTIAL** — per-account exposure projection only | `exposure.py`, P1-3 |
| Skeptic veto blocks trading | **N/A** — no skeptic exists | §11C |
| Missing approval blocks trading | **PARTIAL** — the risk gate *is* the approval; there is no separate artefact that could be missing (P0-4) | — |
| Duplicate execution requests blocked | **TRUE** — DB unique constraint + pre-broker reservation | `models.py:226-232`, `engine.py:920-950` |
| Broker disconnection blocks new orders | **TRUE** — `BrokerConnectionError` when not connected | `engine.py:887-889` |
| Logger failure blocks new orders | **FALSE** — deliberately non-blocking | `engine.py:380-434` (P1-1) |
| Emergency stop prevents new execution | **TRUE** — global scope engaged in the live DB, per-account scope available | `execution_control`, `account_engine.py:161-189` |

---

## 15. Testing and code quality assessment

**Commands run and results (all safe; no production data changed, no broker endpoint
contacted):**

```
$ .venv/bin/python -m pytest -q -p no:warnings
... 1,685 progress marks ... EXIT=0        (/tmp/audit_pytest.log)
$ .venv/bin/python -m pytest tests/test_validation.py -q
........ PYTEST_EXIT=0
$ cd frontend && npm run build
✓ built in 6.39s  EXIT=0                  (during the prior release gate; unchanged since)
```

| Dimension | Assessment | Evidence |
|---|---|---|
| Unit tests | **Broad** — indicators, strategies, sizing, exposure, gate, ledger, adapters, auth, settings | 114 files |
| Integration tests | **Broad** — API routes with `TestClient`, engine worker end-to-end through the factory, migrations applied | `tests/test_engine_worker.py`, `test_migrations.py` |
| Broker adapter tests | **Broad but simulated** — no test opens a real socket; the cTrader order encoder is unit-tested against fixtures | `tests/test_ctrader_*.py` (11 files), `test_mt5_*.py` (11 files) |
| Risk calculation tests | **Strong** — limits, policies, readouts, sizing per instrument (incl. XAUUSD) | `test_risk.py`, `test_risk_limits.py`, `test_risk_policies.py`, `test_account_sizing.py` |
| Security tests | **Strong** — middleware, roles, redaction, secrets allowlist, deployment isolation | `test_security.py`, `test_deployment_secrets.py`, `test_deployment_isolation.py` |
| Frontend tests | **Static only** + headless render smoke (skips without node/Chrome) | `test_console_*.py` (9 files) |
| End-to-end | **None against a real broker** (correctly), and none as a browser-driven user journey | — |
| Coverage measurement | **Absent** | no coverage tooling |
| Type checking | **Absent** — no `mypy`, no annotations enforcement in CI | — |
| Error handling | **Good discipline** — explicit refusal codes, `BrokerError` taxonomy, fail-closed defaults | `broker/errors.py` |
| Transaction management | **Good** — session-per-operation, commit boundaries at reservation/result | `execution/state.py`, `observability/store.py` |
| Race conditions / concurrency | **Mostly handled** — DB unique constraints for idempotency, lock in `MetricsRegistry`, supervisor owns one loop per engine; **but** in-process state (`_halted`, `_event_dedupe`, control caches) is per-object, so two *processes* would not share a kill-switch decision made in memory until it is persisted | `supervisor.py:62-70`, `execution/control.py` |
| Idempotency | **Strong** | see §0/§11 |
| Background tasks | **Adequate** — threads with stop events, optional process mode, heartbeat monitoring; no external scheduler | `engines/process.py`, `scheduler.py` |
| DB consistency | **Good** — migrations per change, unique constraints carry the invariants | `migrations/versions` |

**Quality gaps that matter for the target architecture:**

1. **No CI** — the 1,685 tests are a manual ritual. A single command in a workflow would
   convert them into a guarantee (P1-6).
2. **No static honesty guard for the *content* of safety copy** — the existing test bans
   eleven specific retired sentences (`test_console_live_copy.py:30-42`) but not the
   currently-false pair in `panels.jsx:223,242` (P0-3). The mechanism is right; the list
   is stale.
3. **No coverage figure** — with 50,974 LOC and 1,685 tests, coverage is unknown, so
   "well tested" is unquantified.
4. **No property-based tests** of the risk gate — the highest-value place for them
   (invariant: *no approved decision has `planned_loss > max_trade_risk`*).


---

## 16. AI integration readiness

| Question | Answer | Evidence |
|---|---|---|
| Does an AI provider abstraction exist? | **No.** One module (`app/ai/explainer.py`) builds commentary from computed indicators. No client, adapter or provider interface | `app/ai/` = `__init__.py` + `explainer.py` |
| Can local AI be supported? | **Yes, structurally** — nothing in risk or execution would change, because the explainer is downstream-only | `explainer.py:1-10` |
| Are external AI calls optional? | **Yes — currently zero external calls** | no LLM SDK in `requirements.lock` |
| Do AI failures fail safely? | **Yes by omission** — nothing to fail; the route is advisory and only 4xx/5xx for data problems | `routes_ai.py` |
| Are AI outputs structured and validated? | **Yes** — `Explanation` dataclass, `advisory_only=True`, `can_execute=False`, `can_approve_trades=False` | `explainer.py:29-90` |
| Are agent decisions reproducible and auditable? | **Not applicable yet** — deterministic inputs make the explainer reproducible; no agent decision log exists | — |
| Are AI instructions prevented from reaching broker tools? | **Yes, structurally** — `app/ai/` imports no broker/execution/risk module, and no tool-calling surface exists | grep evidence |
| Can agent timeouts and costs be controlled? | **Not implemented** — no timeout, budget or token accounting, because no external model is called | — |

**Allocation judgement (matching the brief).** SCOUT/ANALYST/SKEPTIC can become AI-assisted
*proposal generators* precisely because they would sit upstream of `risk/gate.py`, which
stays deterministic. DATA GUARD, RISK, PORTFOLIO GUARD, SUPERVISOR, EXECUTOR and LOGGER
must remain deterministic — and today DATA GUARD, RISK, EXECUTOR already are.

**Prerequisites before any AI is added (in this order):**

1. An **agent I/O contract** — pydantic schemas for proposal / challenge / veto carrying
   `model`, `prompt_hash`, `temperature`, `evidence_refs`, and a `max_position_hint` that
   the deterministic RISK ignores by construction.
2. A **record per agent decision** (§20.4) so AI decisions are auditable, reproducible and
   cost-observable.
3. A **timeout + kill** path: an agent past its budget yields `BLOCKED`, never a default
   approval.
4. A **no-tool rule enforced by construction**: agent modules may not import `app.broker`,
   `app.execution` or `app.risk`. Statically testable (the honesty tests show the pattern).


---

## 17. Execution safety assessment (the deep version)

### 17.1 The submission path, stage by stage

```
POST /api/autotrader/ticket | /cycle                  (routes_autotrader.py:786,852)
  ├── settings.ctrader_demo_autotrade_enabled?        → 409 AUTOTRADE_DISABLED
  ├── _require_engine()                               → connected engine or 409
  ├── authorisation.require(engine.mode)              → ExecutionDisabled / LiveTradingRefused
  └── autotrade.submit_ticket / run_cycle
        └── ExecutionEngine.submit(signal)            (engine.py:684)
              ├── confidence < min_confidence         → LOW_CONFIDENCE
              ├── self._halted                        → KILL_SWITCH
              ├── runtime.execution_paused()          → EXECUTION_PAUSED
              ├── runtime.routing() == research_only  → RESEARCH_ONLY
              ├── authorisation.require(mode)         → raises
              └── for adapter in self._targets():     (routing decides *which* broker)
                    _submit_one(adapter, signal)      (engine.py:882)
                      ├── adapter.is_connected        → BrokerConnectionError
                      ├── store.reserve(entry)        → DUPLICATE (DB idempotency)
                      ├── rebase entry/stop/target on the broker's own quote
                      ├── tracker.sync()              → DAILY_STATE_UNAVAILABLE
                      ├── _risk_context()             → DAILY_STATE_UNAVAILABLE
                      ├── evaluate_signal()           → RiskLimitBreached (+audit +notify)
                      ├── normalise_volume()          → POSITION_SIZE
                      ├── adapter.submit_market_order(request)
                      └── store.update(result) + lifecycle events
```

The per-account worker path duplicates this in `AccountExecutionEngine.execute`
(`account_engine.py:190-400`) with two additions: the kill switch is read for **global and
account** scopes, and the exposure projection is a separate hard gate.

### 17.2 What is genuinely safe

1. **No request body can enable execution.** No route accepts a flag that changes
   authorisation; gates come from process configuration (`authorisation.from_settings`).
2. **The order is not the request.** Entry price comes from the broker's quote; only
   *distances* travel from the signal (`engine.py:996-1010`), so a forged price cannot
   become a fill price.
3. **Idempotency precedes the broker call** and is a DB constraint — a crash between
   reserve and send leaves a reconcilable open reservation, never a duplicate
   (`engine.py:920-950`, `models.py:226-232`).
4. **A risk rejection is auditable and notifiable**, with failing codes recorded
   (`engine.py:1012-1040`).
5. **Protective policies halt rather than continue** — three consecutive data failures, a
   stale feed, a loss limit or a drawdown breach each produce a `PolicyAction` the
   supervisor applies (`policies.py:77-176`).
6. **A daily-counter persistence failure engages the kill switch** (`engine.py:1130-1160`)
   — the strongest single behaviour in the codebase.

### 17.3 What is not safe enough for autonomous multi-agent operation

| # | Gap | Why it matters | Evidence |
|---|---|---|---|
| G1 | **No execution authorisation artefact** | A supervisor cannot authorise "this account, broker, instrument, direction, volume, stop, target, valid 30 s, single use" because no such object exists. Whoever holds the engine can submit anything the gate accepts | P0-4 |
| G2 | **Decision and execution share a trust domain** | An in-process compromise (bug, plugin, future AI tool call) need only reach `adapter.submit_market_order` | `engine.py:882-1180` |
| G3 | **`TRADING_MODE` is decorative for execution** | "We are in paper mode" is not a defence. The guard is one-directional: `TRADING_MODE=live` is refused without the conjunction (`config.py:743-750`), but `paper` alongside a satisfied conjunction is accepted | P0-2 |
| G4 | **Audit failure does not block** | A silent audit outage is exactly when unattended trading should stop | P1-1 |
| G5 | **Audit trail is editable** | "Immutable" is a claim the schema does not support | P1-2 |
| G6 | **No platform-level sequencing** | Two engines can act on the same correlated idea simultaneously; nothing deduplicates or orders at platform level | `supervisor.py` |
| G7 | **No per-order human confirmation for live** | Live needs configuration + per-account authorisation, never a per-order approval | `routes_autotrader.py:939` |
| G8 | **Partial fills unproven** | `OrderStatus.PARTIAL` exists; no test proves the ledger reconciles a partial fill to the right volume | `broker/models.py:111-127` |

### 17.4 The authorisation artefact the target design needs

Design sketch (recommendation only — this audit implements nothing):

```jsonc
{
  "authz_id": "uuid",
  "issued_by": "SUPERVISOR",              // the only issuer
  "cycle_id": "uuid",
  "account_id": "uuid",                    // Article 1.1 conditions 8-9 resolved here
  "broker": "ctrader|mt5",
  "environment": "demo|live",
  "instrument": "EURUSD",
  "direction": "BUY|SELL",
  "volume": 0.10,
  "stop_price": 1.08320,
  "target_price": 1.09110,
  "max_spread_pips": 1.8,
  "issued_at": "...", "expires_at": "+30s",
  "single_use": true,
  "evidence": { "proposal_id": "...", "challenge_id": "...",
                "risk_decision_id": "...", "portfolio_decision_id": "..." },
  "sig": "ed25519(supervisor_key, sha256(canonical_payload))"
}
```

Executor contract: verify signature → verify expiry → verify account/broker/instrument/
environment match the adapter about to be called → consume (`authz_id` unique row) →
submit → record. Any failure is a refusal with a stable code and **the order is not sent**.
This is the single change that converts in-process trust into a verifiable chain, and it
can be added without touching the risk gate or the adapters.


---

## 18. Detailed architectural gap analysis

Format: **Requirement · Current status · Evidence · Gap · Priority**.

### 18.1 Separation of layers

| Requirement | Current status | Evidence | Gap | Priority |
|---|---|---|---|---|
| Market Data Layer | **Implemented** | `market_data/service.py`, `providers.py`, `storage.py`, `instruments.py` | No comparative multi-source validator | P3 |
| Data Validation Layer | **Partial, distributed** | `quality.py`, `gate.py` (freshness), `policies.py` (stale/failed) | No single owner returning one verdict; no MT5-vs-cTrader cross-check | P2 |
| Intelligence Layer | **Implemented, deterministic only** | `indicators/`, `services/analysis.py`, `ai/explainer.py` | No propose/challenge contract; no decision records | P1 |
| Strategy Layer | **Implemented** | `strategies/` (7 specs, registry, scoring) | Emits live `TradeSignal` objects rather than inert proposals | P1 |
| Risk Management Layer | **Implemented, strong** | `risk/gate.py`, `sizing.py`, `exposure.py`, `account_state.py` | Lives inside the execution object; approval is not an artefact | P0 |
| Portfolio Governance Layer | **Missing** | `exposure.py` is per-account only | No aggregation, no correlation model, no portfolio decision | P1 |
| Trading Orchestration Layer | **Partial** | `engines/supervisor.py` coordinates engines; `autotrade.run_cycle` coordinates one cycle | No stage sequencing, no agent validation, no cycle-level timeout | P1 |
| Execution Layer | **Implemented** | `execution/engine.py`, `account_engine.py`, `broker/*` | Cannot verify an authorisation; it *is* the authorisation | P0 |
| Reconciliation Layer | **Implemented** | `engine.reconcile`, `tracker.sync`, `production/service` for deals | Partial fills and broker-side amendments unproven | P2 |
| Audit and Monitoring Layer | **Partial** | `execution/events.py`, `observability/store.py`, `logging.py`, `metrics.py` | Not tamper-evident, non-blocking on failure, submission-stage rather than decision-stage | P1 |

**Direct execution pathways that bypass governance.** Only one, and it is the one that
matters: `ExecutionEngine._submit_one → adapter.submit_market_order` is reachable by any
caller that holds the engine object, with the risk gate as the only intervening check.
There is no path from an HTTP route to a broker that skips the risk gate — verified by
reading every route that can reach `engine.submit` (`routes_autotrader.py:786,852`,
`autotrade.submit_ticket`, `autotrade.run_cycle`), and by the forbidden-path middleware.

**Components with excessive permissions (principle of least authority):**

1. `ExecutionEngine` — risk caller, idempotency owner, logger, manager, reconciler.
2. `TradingAccountService` (1,871 ln) — registry, credentials, verification, live
   authorisation, engine binding, session orchestration.
3. `AuthService` (1,574 ln) — passwords, tokens, sessions, devices, Telegram linking,
   recovery.
4. `routes_autotrader.py` (1,487 ln) — business rules in a transport module.

### 18.2 Approval pipeline feasibility (the target workflow)

| Stage | Deterministic today? | Exists? | Blocking gap |
|---|---|---|---|
| MARKET DATA | yes | **Yes** | — |
| DATA GUARD | yes | **Partial** | single verdict object; cross-source check |
| SCOUT | can be AI | **Partial** | no scanning loop, no event feed |
| ANALYST | can be AI | **Yes** (deterministic strategies) | proposal document contract |
| SKEPTIC | can be AI | **No** | veto record + reason taxonomy |
| RISK | must be deterministic | **Yes** | authorisation artefact |
| PORTFOLIO GUARD | must be deterministic | **No** | aggregate engine + table |
| SUPERVISOR | must be deterministic | **Partial** | stage sequencing, timeouts, validation |
| EXECUTION AUTHORIZATION | must be deterministic | **No** | signed, single-use, expiring token |
| EXECUTOR | must be deterministic | **Yes** | verify-and-consume contract |
| BROKER | — | **Yes** | — |
| RECONCILIATION | must be deterministic | **Yes** | partial-fill proof |
| LOGGER | must be deterministic | **Partial** | chain + blocking-on-failure policy |

Every stage needs a defined response schema, timeout, failure state and audit record. Today
only the last three have all four.


### 18.3 Requirement-by-requirement gap register

| # | Requirement | Current status | Evidence | Gap | Priority |
|---|---|---|---|---|---|
| 1 | Live trading impossible unless deliberately enabled | **Fails as configured** — it is enabled here | `.env`; `config.py:1035-1067` | Configuration, not code: the conjunction is satisfied on this host | P0 |
| 2 | Paper mode cannot route live | **Not enforced** | `grep trading_mode` → no execution use | Add `TRADING_MODE` to the conjunction or make it advisory in the UI | P0 |
| 3 | Console never misstates the safety model | **Violated** | `panels.jsx:221,223,242`; `SettingsCentre.jsx:312` | Quote the server posture; extend `STALE_CLAIMS` | P0 |
| 4 | Single-use, verifiable execution authorisation | **Missing** | `execution/authorisation.py` has no token | Build the artefact (§17.4) | P0 |
| 5 | Deterministic risk gate | **Met** | `risk/gate.py:120-351` | — | — |
| 6 | Risk cannot increase budget | **Met** | `size_position` invalid rather than larger | — | — |
| 7 | Aggregate portfolio limits | **Missing** | `exposure.py` per-account | Aggregator + table + gate | P1 |
| 8 | Correlation-aware exposure | **Missing** | currency-cluster check only | Correlation model | P2 |
| 9 | Independent challenge (SKEPTIC) | **Missing** | — | Agent + veto record | P1 |
| 10 | Economic-event awareness | **Missing** | `CalendarPage.jsx:30` | Provider + table + gate hook | P1 |
| 11 | Tamper-evident audit trail | **Missing** | no hash in any audit module | `prev_hash` chain + verification route | P1 |
| 12 | Audit failure blocks new orders | **Not implemented (deliberate)** | `engine.py:380-434` | Split policy: block entries, allow protective closes | P1 |
| 13 | Idempotent submission | **Met** | `uq_execution_order`, reserve-before-send | — | — |
| 14 | Durable kill switch, fail-closed | **Met** | `execution/control.py` | — | — |
| 15 | Account identity precondition | **Met** | `account_sessions.py` (AM-4) | — | — |
| 16 | Demo/live isolation | **Met** | `config.py:890-900` | — | — |
| 17 | Broker-independent execution | **Met** | `BrokerAdapter` + routing | — | — |
| 18 | Real MT5 order submission | **Implemented, unverified live** | `mt5.py`, `bridge/mt5_bridge/` | Demo verification run | P2 |
| 19 | Real cTrader order submission | **Implemented, unverified live** | `ctrader_execution_transport.py`, `ctrader_orders.py` | Demo verification run | P2 |
| 20 | Partial-fill handling | **Modelled, unproven** | `OrderStatus.PARTIAL` | Test + reconciliation rule | P2 |
| 21 | Reconciliation covers amendments | **Partial** | `engine.reconcile` compares ids/volumes | Broker-side SL/TP edits not compared | P2 |
| 22 | Multi-account, multi-engine | **Met** | 27 tables, `uq_engine_account` | — | — |
| 23 | Per-account scoped settings actually applied | **Partial (inert)** | `configuration_entries = 0` | Use the registry; surface divergence | P2 |
| 24 | Scoped settings fail loudly | **Violated** | `factory.py:98-106` | Refuse or warn in the payload | P1 |
| 25 | Full frontend configuration | **Mostly met** | §13 | Symbols/timeframes/routing remain env-level | P2 |
| 26 | Secrets never exposed | **Met** | write-only allowlist + fingerprints | — | — |
| 27 | Auth with roles + revocation | **Met** | `security.py`, `auth/service.py` | — | — |
| 28 | Rate limiting across processes | **Partial** | in-memory deque | Redis or single-worker enforcement | P2 |
| 29 | CI on every push | **Missing** | no workflows | Workflow: pytest + vite build | P1 |
| 30 | Coverage measurement | **Missing** | no tooling | Coverage threshold | P1 |
| 31 | Type checking | **Missing** | no mypy | At least `risk/` and `execution/` | P1 |
| 32 | Real-time console updates | **Missing** | polling only | SSE/WebSocket for lifecycle events | P3 |
| 33 | Metrics export | **Missing (documented future)** | `metrics.py:6-10` | `/metrics` exporter | P3 |
| 34 | Intelligence Desk surface | **Partial scaffolding** | `CommandCentre.jsx`, `readiness.py` | Agent/cycle/decision views (§18.4) | P2 |
| 35 | AI provider abstraction | **Missing** | `ai/explainer.py` only | Provider interface, offline mode, budgets | P1 |


### 18.4 Intelligence Desk feasibility

**Feasible, and cheaper than it looks.** The console already has the primitives: a nav
registry (`NAV_ITEMS`), provenance chips (`StatTile.source`), a `Drawer` for detail sheets,
a readiness resolver reporting *per-scope* reasons (`readiness.py:70-130`), and an
append-only event store with severity/category (`observability/store.py:78-130`).

| Desk element | Source today | Needed |
|---|---|---|
| Agent status | **none** | `agent_runs` table + `/api/agents/status` |
| Agent responsibilities | static docs | registry of agent descriptors (JSON) |
| Current trading cycle | `run_cycle` result | `cycles` table + `/api/cycles/current` |
| Market evidence | `analysis/indicators`, `quotes` | evidence reference ids |
| Scout discoveries | `analysis/scan` | persist discoveries with TTL |
| Analyst conclusions | `signals` | proposal documents |
| Skeptic challenges / vetoes | **none** | `challenges`, `vetoes` + reason taxonomy |
| Risk calculations | `risk-state`, `exposure` | decision ids (today transient) |
| Portfolio exposure | **none** | `portfolio_snapshots` |
| Supervisor decisions | `readiness`, `policies` | `supervisor_decisions` |
| Execution authorisations | **none** | the §17.4 artefact + state listing |
| Broker execution status | `executions`, `brokers/health` | already sufficient |
| Reconciliation results | `reconcile` | already sufficient |
| Audit history | `notifications/events`, `logs` | chain-verification indicator |

Integration point: a new **Intelligence Desk** page in the `CORE` group beside
`Command Centre`, fed by one aggregate endpoint (`/api/intelligence/desk`) so the desk
cannot disagree with the pages it summarises. It must be **read-only** — no agent
triggers, no approval buttons, no ticket form — consistent with Article 1.2 and with the
existing `CommandPalette` decision not to expose state-changing shortcuts.

---

## 19. Prioritised technical debt register

| ID | Debt | Impact | Effort | Priority |
|---|---|---|---|---|
| D1 | Live-capable `.env` on a "paper" deployment; `TRADING_MODE` not a gate | A misread posture becomes a real order | S | **P0** |
| D2 | Console asserts live is impossible | Operator stops looking at the real gate | S | **P0** |
| D3 | No execution authorisation artefact | No verifiable chain of authority; blocks multi-agent | M | **P0** |
| D4 | Audit trail not tamper-evident | Post-incident forensics unreliable | M | P1 |
| D5 | Audit failure does not block entries | Unattended trading without a record | S | P1 |
| D6 | No portfolio aggregation | Correlated multi-engine risk invisible | L | P1 |
| D7 | `scoped_settings` silent fallback | Console and engine can disagree on limits | S | P1 |
| D8 | No SKEPTIC / decision records | Target architecture impossible | L | P1 |
| D9 | No CI, coverage or type checking | Regressions land silently | S | P1 |
| D10 | No economic-event source | SCOUT incomplete | M | P1 |
| D11 | `ExecutionEngine` does five jobs (1,748 ln) | Hard to review; wide blast radius | L | P2 |
| D12 | `accounts/service.py` 1,871 ln | Same | L | P2 |
| D13 | Config registry unused live | Per-account limits are theoretical | M | P2 |
| D14 | Rate limiter process-local | Brute-force resistance resets | S | P2 |
| D15 | Partial fills unproven | Ledger drift on real fills | M | P2 |
| D16 | Business logic in `routes_autotrader.py` | Duplication with `execution/` | M | P2 |
| D17 | Duplicated policy logic (`policies.py` vs `gate.py`) | Two sources of truth | M | P2 |
| D18 | No WebSocket/SSE console updates | Stale operator view | M | P3 |
| D19 | No metrics exporter | Blind operations | S | P3 |
| D20 | No CSP header | XSS blast radius | S | P3 |
| D21 | Stale docs (9 milestone plans, status page) | Onboarding cost | S | P3 |


---

## 20. Recommended target architecture

### 20.1 Layering with explicit authority

```
┌──────────────────────────────────────────────────────────────────────┐
│ PRESENTATION  React console (read-only by construction; requests only)│
└───────────────┬──────────────────────────────────────────────────────┘
                │ HTTP (API key / bearer, roles, rate limit, body caps)
┌───────────────▼──────────────────────────────────────────────────────┐
│ API  routes_*  — validation only; no business rules                  │
└───────────────┬──────────────────────────────────────────────────────┘
┌───────────────▼─────────────────────────────────────────────────────┐
│ ORCHESTRATION  SUPERVISOR (deterministic)                           │
│  • one cycle at a time per account; global cycle id                 │
│  • enforces stage order, timeouts, schema validation                │
│  • the ONLY issuer of an ExecutionAuthorisation                     │
└───┬───────────┬───────────┬───────────┬───────────┬─────────────────┘
    │           │           │           │           │
┌───▼───┐ ┌─────▼─────┐ ┌───▼────┐ ┌────▼─────┐ ┌───▼──────────────┐
│SCOUT  │ │ ANALYST   │ │SKEPTIC │ │ DATA     │ │ RISK  (pure)     │
│(AI ok)│ │ (AI ok)   │ │(AI ok) │ │ GUARD    │ │ PORTFOLIO GUARD  │
│propose│ │ proposal  │ │ veto   │ │(determ.) │ │ (deterministic)  │
└───┬───┘ └─────┬─────┘ └───┬────┘ └────┬─────┘ └───┬──────────────┘
    └───────────┴───────────┴───────────┴───────────┘
                        │ evidence + decisions (append-only, chained)
┌───────────────────────▼─────────────────────────────────────────────┐
│ EXECUTOR (deterministic)                                            │
│  verify authz → consume → adapter → record → reconcile              │
└───────────────────────┬─────────────────────────────────────────────┘
┌───────────────────────▼─────────────────────────────────────────────┐
│ BROKER ADAPTERS  BrokerAdapter (MT5: sim|bridge|native · cTrader)   │
└─────────────────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────────────────┐
│ LOGGER  chained audit trail (hash-linked), failure policy per stage │
└─────────────────────────────────────────────────────────────────────┘
```

**Rules that make the diagram true (each one testable):**

1. Agent modules may not import `app.broker`, `app.execution` or `app.risk`.
2. Only `ORCHESTRATION` may construct an `ExecutionAuthorisation`.
3. Only `EXECUTOR` may call `adapter.submit_*`, and it must present an authorisation.
4. `RISK` and `PORTFOLIO GUARD` are pure functions over a context object — no sockets.
5. `LOGGER` writes are chained; a failed chain write blocks new **entries**, never closes.
6. Every stage returns a typed verdict with `status ∈ {OK, BLOCKED, ERROR, TIMEOUT}`.

### 20.2 What to keep, unchanged

`risk/gate.py` (the whole check list), `risk/sizing.py`, `risk/exposure.py`,
`execution/state.py` (ledger + idempotency), `execution/control.py` (durable kill switch),
`execution/account_sessions.py` (AM-4), `broker/base.py` + both adapters,
`market_data/quality.py`, `observability/logging.py`, `credentials/cipher.py`,
`runtime_config/*`, `strategies/registry.py`, and the 1,685-test suite.

### 20.3 The five new seams (minimum change, maximum separation)

| Seam | New module | Wraps | Why |
|---|---|---|---|
| 1 | `app/agents/contracts.py` | pydantic proposal/challenge/veto/verdict schemas | One I/O language for every stage |
| 2 | `app/agents/portfolio.py` | `exposure.py` across accounts | The missing PORTFOLIO GUARD |
| 3 | `app/execution/authorisation_token.py` | `authorisation.py` | Signed, expiring, single-use authorisation |
| 4 | `app/execution/supervisor.py` (cycle) | `autotrade.run_cycle` | Stage ordering, timeouts, validation |
| 5 | `app/observability/chain.py` | `events.py`, `store.py` | Hash-linked, verifiable audit rows |

Note what is *not* on that list: no rewrite of the engine, no new broker code, no schema
migration of existing tables (only additive ones), and no change to the live conjunction.

### 20.4 Minimum additive schema (five tables)

```
agent_runs(id, cycle_id, agent, status, started_at, ended_at, model, prompt_hash,
           cost_units, verdict_code, evidence_refs jsonb)
decision_records(id, cycle_id, stage, subject_type, subject_id, status, codes[],
                 summary, evidence_refs jsonb, created_at)
execution_authorisations(id uuid PK, cycle_id, account_id, broker, environment,
                         instrument, direction, volume, stop_price, target_price,
                         issued_at, expires_at, consumed_at, consumed_by_order_id,
                         signature, payload_sha256)
portfolio_snapshots(id, taken_at, scope, gross_pct, by_symbol jsonb,
                    by_currency jsonb, by_strategy jsonb, decision_code)
audit_chain(seq BIGSERIAL, recorded_at, stream, payload_sha256, prev_sha256, signature)
```

`audit_chain` is the tamper-evidence primitive: `prev_sha256` links each row to its
predecessor, and a verification endpoint recomputes the chain. It is additive and can
coexist with `execution_events` (which stays as the human-readable view).


---

## 21. Phased implementation roadmap

Each milestone lists objective, modules, dependencies, files, acceptance criteria, tests,
risks and completion conditions. **No milestone may relax the live conjunction, and none
starts before explicit approval of this report.**

### M0 — Codebase audit and architecture approval *(this document)*

* **Objective:** agree the current state and the target seams.
* **Deliverable:** this report; no code change.
* **Acceptance:** report reviewed; P0 items accepted or explicitly deferred in writing.
* **Completion:** signed-off decision log entry in `docs/CONSTITUTION.md` style (a new AM).

### M1 — Agent framework and permission boundaries

* **Objective:** the contracts and the *absence* of authority. No trading behaviour change.
* **Modules:** `app/agents/contracts.py`, `app/agents/base.py` (protocol), `agent_runs`
  table, `/api/agents/status` (read-only).
* **Depends on:** M0.
* **Files:** new `app/agents/*`, migration `0022_agent_runs`, `tests/test_agent_contracts.py`,
  `tests/test_agent_permissions.py`.
* **Acceptance:** (a) every verdict schema validates and rejects unknown fields;
  (b) a static test proves no module under `app/agents/` imports
  `app.broker`/`app.execution`/`app.risk`; (c) no route under `/api/agents` accepts a
  write that changes trading state.
* **Tests:** schema round-trips, forbidden-import test, route permission test.
* **Risk:** scope creep into "agent does something"; mitigated by the import test.
* **Complete when:** agents exist as typed, inert, logged components.

### M2 — DATA GUARD and real market-data validation

* **Objective:** one verdict for data integrity, replacing three distributed opinions.
* **Modules:** `app/market_data/guard.py` (single `DataVerdict`), optional cross-source
  comparison hook (MT5 vs cTrader) behind a flag that defaults off.
* **Depends on:** M1 (verdict schema).
* **Files:** `market_data/guard.py`, `market_data/quality.py` (reuse), `risk/gate.py`
  (consume verdict, keep existing checks), `tests/test_data_guard.py`.
* **Acceptance:** stale/gapped/duplicate/inconsistent inputs each produce a distinct code;
  the gate's behaviour with the guard verdict is byte-identical to today for existing
  scenarios (regression suite proves it).
* **Tests:** property tests over synthetic frames; regression equality of gate decisions.
* **Risk:** changing gate outcomes; mitigated by differential testing against current code.
* **Complete when:** DATA GUARD is the single source of data truth and the gate is unchanged
  in behaviour.

### M3 — SCOUT, ANALYST and SKEPTIC

* **Objective:** propose → analyse → challenge, as *records*, with no execution authority.
* **Modules:** `app/agents/scout.py`, `analyst.py`, `skeptic.py`, `decision_records` table,
  optional economic-events provider (`market_data/events.py` + table, flag off by default).
* **Depends on:** M1, M2.
* **Files:** new agent modules, migration `0023_decision_records`, `tests/test_agents_*.py`.
* **Acceptance:** a cycle produces a proposal, a challenge and a verdict, all persisted and
  linked by `cycle_id`; the veto path produces `BLOCKED` with reason codes; AI is optional
  and its absence yields `SKIPPED`, not approval.
* **Tests:** deterministic fixtures for each agent; timeout injection → `TIMEOUT`;
  AI-disabled run → identical deterministic outcome.
* **Risk:** AI cost/latency; mitigated by offline-first design and per-agent budgets.
* **Complete when:** the three agents are inert advisors whose output a supervisor could
  read, and nothing can trade on their say-so alone.

### M4 — RISK extension and PORTFOLIO GUARD

* **Objective:** the missing aggregate layer, plus a decision artefact for risk.
* **Modules:** `app/risk/portfolio.py` (aggregate + correlation clusters),
  `portfolio_snapshots` table, `/api/risk/portfolio`.
* **Depends on:** M1; independent of M3 in code, sequenced for review flow.
* **Files:** `risk/portfolio.py`, `risk/gate.py` (accept optional portfolio decision),
  migration `0024_portfolio_snapshots`, `tests/test_portfolio_guard.py`.
* **Acceptance:** two accounts holding correlated longs are refused once the aggregate cap
  is hit; a single account's behaviour is unchanged; every portfolio decision is persisted
  and referenced from the risk decision.
* **Tests:** cross-account fixtures, correlation fixtures, cap boundaries, regression of
  single-account decisions.
* **Risk:** over-blocking legitimate trades; mitigated by a shadow/observe mode first
  (compute and record, do not enforce) for one release.
* **Complete when:** the platform, not just an account, has a risk budget — with evidence.

### M5 — SUPERVISOR and execution authorisation

* **Objective:** the deterministic chain and the signed authorisation artefact.
* **Modules:** `app/execution/supervisor.py` (cycle), `app/execution/authorisation_token.py`,
  `execution_authorisations` table.
* **Depends on:** M1–M4.
* **Files:** new supervisor/token modules, `routes` for cycle status (read-only),
  migration `0025_execution_authorisations`, `tests/test_supervisor_cycle.py`,
  `tests/test_authorisation_token.py`.
* **Acceptance:** the executor refuses with a stable code for each of: missing signature,
  bad signature, expired, wrong account, wrong broker, wrong instrument, wrong environment,
  already consumed; a valid token is consumed exactly once; an unconsumed token never sends
  an order.
* **Tests:** one test per refusal code; concurrency test proving single use under parallel
  submits; a test proving `TRADING_MODE` is now consulted (P0-2 resolution).
* **Risk:** the largest single change; mitigated by keeping the old path available behind a
  flag for one release, with both paths logging their decision.
* **Complete when:** no order is possible without a consumed, verified authorisation.


### M6 — MT5 and cTrader execution adapters, hardened

* **Objective:** prove what exists; close the partial-fill and amendment gaps.
* **Modules:** `broker/mt5.py`, `broker/ctrader_execution_transport.py`,
  `execution/tracker.py`.
* **Depends on:** M5.
* **Files:** adapter modules, `tests/test_partial_fills.py`,
  `scripts/verify_mt5_account.py`, `scripts/verify_ctrader_account.py` (both already exist).
* **Acceptance:** a demo fill, a partial fill and a broker-side SL amendment each reconcile
  to a single ledger row with correct volume and stop; an ambiguous timeout is never
  retried; verification runs are documented with timestamps and outputs.
* **Tests:** simulated partial-fill fixtures for both adapters; reconciliation idempotency.
* **Risk:** needs a demo account and (for MT5) a Windows host.
* **Complete when:** both adapters have a *recorded* demo verification, not a claim.

### M7 — LOGGER: chained audit trail and reconciliation proof

* **Objective:** tamper evidence, plus a failure policy per stage.
* **Modules:** `app/observability/chain.py`, `audit_chain` table,
  `/api/audit/verify` (read-only), failure-policy split.
* **Depends on:** M1, M5.
* **Files:** new chain module, migration `0026_audit_chain`, `execution/engine.py`
  (a chain-write failure blocks new entries, allows closes), `tests/test_audit_chain.py`.
* **Acceptance:** altering any row breaks verification with the first bad `seq` named; a
  simulated chain outage refuses new entries while still allowing a protective close.
* **Tests:** tamper detection, chain rebuild, failure-policy test.
* **Risk:** write amplification; mitigated by batching and per-stream chains.
* **Complete when:** "immutable audit trail" is true and testable.

### M8 — Intelligence Desk

* **Objective:** the console surface over decisions, cycles and authorisations.
* **Modules:** `frontend/src/pages/IntelligenceDesk.jsx`, `/api/intelligence/desk`.
* **Depends on:** M1–M7 (it needs records to display).
* **Files:** new page + `App.jsx` nav entry, `tests/test_intelligence_desk_copy.py`
  (extends the honesty pattern: the desk may not assert what the API does not send).
* **Acceptance:** every element links to its record id; a missing record renders *unknown*,
  never zero or a green chip; no desk control changes trading state.
* **Tests:** static copy tests + headless render smoke on the new page.
* **Risk:** second source of truth; mitigated by one aggregate endpoint.
* **Complete when:** an operator can answer "why did (or didn't) this trade happen?" on one
  screen.

### M9 — Simulation, backtesting and paper trading through the full chain

* **Objective:** exercise the whole pipeline without a broker.
* **Modules:** reuse `backtest/` + `paper/` behind the supervisor; add a replay driver.
* **Depends on:** M5, M7.
* **Files:** `app/agents/replay.py`, `tests/test_full_chain_paper.py`.
* **Acceptance:** a multi-day replay reproduces identical decisions on re-run
  (determinism), and a full cycle runs on the paper adapter with the authorisation consumed.
* **Tests:** determinism test, full-chain integration test.
* **Risk:** slow suite; mitigated by a small pinned dataset.
* **Complete when:** the target pipeline is proven without contacting a broker.

### M10 — Demo account validation

* **Objective:** first contact with a real broker under the new chain.
* **Modules:** verification scripts; no application change expected.
* **Depends on:** M6, M9.
* **Acceptance:** a **demo** fill through supervisor → authorisation → executor →
  reconciliation, with the audit chain verifying afterwards, run with
  `EXECUTION_ENVIRONMENT=demo` and a demo-authorised account only.
* **Tests:** the run itself, recorded; regression suite green.
* **Risk:** accidental live routing — mitigated by `APP_ENV` gating plus a demo-only
  assertion in the script that refuses a live host.
* **Complete when:** a demo trade exists that the platform can prove it authorised.

### M11 — Independent security and execution-safety review

* **Objective:** adversarial review before any live consideration.
* **Depends on:** M1–M10.
* **Acceptance:** an external reviewer re-derives §14's invariant table from code and reaches
  the same answers; every P0 finding is closed with a regression test that fails when the
  fix is reverted.
* **Complete when:** the invariants are enforced by tests, not by documentation.


---

## 22. Acceptance criteria for the target platform

Complete when **all** of the following are demonstrable by a test that fails if the
behaviour is removed:

| # | Criterion |
|---|---|
| A1 | No order can be submitted without a verified, unexpired, unconsumed authorisation (`authz_id`) — one test per refusal code |
| A2 | An authorisation is single-use under concurrent submission |
| A3 | `TRADING_MODE=paper` (or `research`) makes a live order impossible, and a test proves it |
| A4 | A `demo` deployment refuses a `live` authorisation and vice versa, in both directions |
| A5 | The risk gate cannot approve a decision exceeding `max_trade_risk` or `max_open_risk` (property test) |
| A6 | The portfolio guard refuses an order that would breach an aggregate cap across two accounts |
| A7 | A SKEPTIC veto produces `BLOCKED` and no authorisation is issued |
| A8 | A stage timeout produces `TIMEOUT` and no authorisation is issued |
| A9 | Audit-chain verification detects an altered row and names the first broken `seq` |
| A10 | A chain-write failure blocks new entries and still permits a protective close |
| A11 | No module under `app/agents/` imports a broker, execution or risk module (static test) |
| A12 | Every console claim about live capability is derived from `/api/status`, enforced by a static test with a maintained stale-claim list |
| A13 | The Intelligence Desk renders *unknown* for a missing record — never zero or a green chip |
| A14 | Duplicate submission of one signal produces exactly one broker call (existing test, kept) |
| A15 | Disconnection, stale feed and missing candle each refuse new entries with distinct codes |
| A16 | The full suite runs in CI on every push, with a coverage floor and a type check on `risk/` and `execution/` |

---

## 23. Final architectural recommendation

**Do not rebuild. Re-seam.**

This codebase already contains the expensive, hard-to-fake parts of a trading platform: a
deterministic risk gate with ~30 named checks, a durable idempotency ledger, a fail-closed
kill switch, two real broker protocol implementations, per-account credential custody,
migrations for every schema change, and 1,685 passing tests. Replacing that would be the
worst possible use of effort.

What it lacks is **authority separation**: the object that decides is the object that acts,
and the record of both is editable. The five seams in §20.3 — agent contract, portfolio
guard, signed authorisation token, cycle supervisor, chained audit trail — convert
in-process trust into a verifiable chain without touching the risk gate, the adapters, or
the existing schema beyond additive tables.

Sequencing matters more than scope. **M1 (inert agents) → M5 (authorisation) → M7 (chain)**
delivers most of the safety value. M3 (SCOUT/ANALYST/SKEPTIC) delivers the intelligence and
should not start until the executor can *refuse* an unauthorised instruction — otherwise new
intelligence only adds new ways to reach the same unguarded seam.

**Two P0 decisions belong to the owner before anything else:**

1. Decide whether this deployment is *meant* to be live-capable. If yes, record it as an
   amendment and make it visible in the console and startup logs. If not, turn
   `LIVE_TRADING_ENABLED` off, set `EXECUTION_ENVIRONMENT=demo`, and add a startup assertion
   that refuses to boot a `paper` deployment with a live execution environment — the exact
   contradiction that exists today.
2. Remove the hardcoded "live is impossible" console copy, or derive it from the server
   posture. A console that lies about the safety model is worse than one that over-promises,
   because it trains the operator to stop checking.


### 23.1 The seven questions, answered

| Question | Answer |
|---|---|
| **What can we reuse?** | Everything in §20.2: `risk/gate.py`, `risk/sizing.py`, `risk/exposure.py`, `execution/state.py`, `execution/control.py`, `execution/account_sessions.py`, `broker/base.py` + both adapters, `market_data/quality.py`, `observability/logging.py`, `credentials/cipher.py`, `runtime_config/*`, `strategies/registry.py`, and the whole 1,685-test suite |
| **What needs refactoring?** | `ExecutionEngine` split into risk-caller / submitter / manager / reconciler; `scoped_settings` must fail loudly instead of falling back; `routes_autotrader.py` business logic moved into `execution/`; duplicated policy logic (`policies.py` vs `gate.py`) unified |
| **What is missing?** | Portfolio guard, SKEPTIC and decision records, execution authorisation token, chained audit trail, economic-events source, agent timeouts/budgets, CI + coverage + type checking |
| **What is currently unsafe?** | A live-capable configuration on a "paper"-labelled deployment (P0-1); `TRADING_MODE` not gating execution (P0-2); false console safety copy (P0-3); no verifiable authorisation (P0-4); audit failure not blocking (P1-1); editable audit rows (P1-2); silent scoped-settings fallback (SEC-1); startup logging "live trading disabled" while live is authorised (SEC-4) |
| **What is the biggest architectural weakness?** | Decision and execution share one trust domain — there is no authorisation artefact between "risk approved" and "order sent" |
| **What should we implement first?** | Configuration and console-honesty fixes immediately (they are hours, not weeks); then M1 (inert agent contracts + `agent_runs`), M5 (signed authorisation + supervisor), M7 (chained audit) |
| **What must never be allowed to happen?** | (a) a browser control, agent, AI response or strategy enabling live trading; (b) an order without a consumed, verified, single-use authorisation; (c) a "paper"/"research" deployment able to route a live order; (d) a kill switch that a restart silently re-arms; (e) an audit trail that can be edited, or that fails open for new entries; (f) an aggregate risk budget any single engine can exceed alone |

---

## Appendix A — Files inspected (selection)

`app/main.py`, `app/config.py`, `app/safety.py`, `app/security.py`,
`app/api/middleware.py`,
`app/api/routes_{accounts,autotrader,engines,market,risk,settings,system,deployment,telegram,ctrader,ctrader_oauth,mt5,paper,research,strategies,ai,command_centre,config_registry}.py`,
`app/api/schemas.py`, `app/db/models.py`, `app/db/bootstrap.py`,
`app/execution/{authorisation,engine,account_engine,autotrade,control,events,state,tracker,readiness,validation,account_sessions}.py`,
`app/engines/{supervisor,worker,factory,policies,service,process}.py`,
`app/risk/{gate,sizing,account_sizing,exposure,account_state,readout}.py`,
`app/strategies/{registry,builtins,base,factory,scoring}.py`,
`app/market_data/{service,quality,quotes,instruments,providers,synthetic,factory,base}.py`,
`app/broker/{base,models,errors,mt5,mt5_connection,mt5_account,mt5_gateway,ctrader,ctrader_session,ctrader_execution,ctrader_execution_transport,ctrader_orders,ctrader_protocol,ctrader_ws_transport,ctrader_oauth}.py`,
`app/accounts/{service,session_service}.py`, `app/auth/service.py`,
`app/credentials/cipher.py`, `app/runtime_config/{schema,service}.py`,
`app/config_registry/service.py`,
`app/observability/{logging,metrics,store,notifications}.py`, `app/ai/explainer.py`,
`app/deployment/env_secrets.py`, `app/backtest/{engine,sweep}.py`,
`bridge/mt5_bridge/*` (11 modules),
`frontend/src/{App.jsx,lib/api.js,components/ui.jsx,components/CommandPalette.jsx,pages/settings/SettingsCentre.jsx,pages/settings/panels.jsx,pages/CalendarPage.jsx,pages/CommandCentre.jsx}`,
`tests/test_console_live_copy.py` + 113 further test modules,
`docs/{CONSTITUTION,WHITEPAPER,ARCHITECTURE_AUDIT,PRODUCTION_READINESS_AUDIT,PROJECT_STATUS,BROKER_ADAPTER_STATUS,FRONTEND_SETTINGS_AUDIT}.md`,
`docker-compose.prod.yml`, `requirements.txt`, `requirements.lock`, `pytest.ini`.

## Appendix B — Audit guarantees

| Guarantee | Status |
|---|---|
| Audit completion | **Complete** — 23 deliverables, gap register, debt register, roadmap, acceptance criteria |
| Source code modified | **No** — the only filesystem change is this report (`git status` shows exactly one untracked path) |
| Broker orders submitted | **None** — no session opened, no order endpoint called; the suite uses simulated adapters under `APP_ENV=test` |
| Migrations run | **None** |
| Environment or credentials changed | **None** — configuration was *read* (`Settings`, `ExecutionAuthorisation`) and reported |
| Live trading enabled by this audit | **No** |
| Git branch/commit/push changed | **No** — HEAD remains `cd7c810`, `main` in sync with `origin/main` |
| Secrets printed | **No** — only key names, booleans and `****last4`-class facts |

### Appendix B.1 — One thing this report could not verify

The live PostgreSQL database contains **13** `execution_events` rows and **113**
`settings_audit` rows, and the two active accounts are demo with
`live_authorisation_state=not_requested`. Those counts were read in a
`default_transaction_read_only=on` transaction. Whether the real cTrader or MT5 transports
would succeed against the broker *today* is **not** proven here — and it must not be inferred
from the code. Milestone M6/M10 exist precisely to replace that inference with a recorded
demo verification.

