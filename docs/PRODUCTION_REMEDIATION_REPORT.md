# MtaaGrid Auto — Production Remediation Report

**Date:** 2026-12-03
**Scope:** every fix applied after `docs/PRODUCTION_READINESS_AUDIT.md`
**Safety posture throughout:** `TRADING_MODE=paper`, `LIVE_TRADING_ENABLED=false`,
`EXECUTION_ENABLED=false`, `MT5_SIMULATED=true`, `CTRADER_EXECUTION_ENABLED=false`,
`CTRADER_EXECUTION_SIMULATED=true`, `HYBRID_DUAL_EXECUTION=false`.

---

## 1. Test results

```
$ python -m pytest -q
407 passed, 1 warning in 29.34s
```

Baseline before remediation: **293 passed**. New coverage: **83 tests** across
`test_security.py`, `test_authorisation.py`, `test_risk_limits.py`,
`test_execution_control.py`, `test_notifications.py`, `test_system_endpoints.py`,
`test_backtest_validation.py`, `test_console.py`, plus additions to
`test_market_data.py`.

Two pre-existing tests were updated (not weakened) because the remediation made
their assumption obsolete — both changes are listed in §5.

---

## 2. CRITICAL fixes

### 2.1 Durable kill switch and daily counter (restart safety)

**Defect (reproduced).** The engine's halt flag and trade counter lived in
memory. A new engine constructed against the same ledger reported
`halted=False`, and `MAX_DAILY_TRADES` restarted from zero.

**Change.**
* new model `ExecutionControl` (`scope`, `halted`, `halt_reason`, `halted_at`,
  `trades_today`, `day`) with migration `0005_execution_control`;
* `app/execution/control.py` — `DatabaseExecutionControl` (durable) and
  `InMemoryExecutionControl` (tests), same interface;
* engine loads the record at construction; **an unreadable record starts halted**
  (`CONTROL_STATE_UNAVAILABLE`);
* `kill_switch()` persists first, `release_kill_switch()` raises if it cannot
  persist the release;
* `_state_for()` seeds the day's count from the record and refuses the
  submission (`DAILY_STATE_UNAVAILABLE`) if it cannot be read;
* a failed counter write after a submission engages the kill switch;
* `/halt` works **before** a broker is connected; `/release` requires the typed
  confirmation and an armed layer.

**Evidence.** `tests/test_execution_control.py` (6 tests) and
`test_restart_recovery_cannot_bypass_authorisation`.

### 2.2 Authentication and startup hardening

**Defect.** No endpoint required a credential, and nothing stopped a
`development` configuration from being served publicly.

**Change.**
* `API_AUTH_ENABLED`, `API_KEY` (`SecretStr`), `API_KEY_PREVIOUS` (rotation),
  `API_AUTH_PUBLIC_PATHS`, constant-time comparison;
* `AuthenticationMiddleware` in `app/security.py`, applied to everything but
  probes and `/static/*`;
* `Settings._environment_guard` refuses `APP_ENV=staging|production` without
  auth, a strong key, rate limiting, security headers, `ALLOWED_HOSTS` and a
  PostgreSQL URL;
* OpenAPI/Swagger is never published in production (`docs_available`).

**Evidence.** `tests/test_security.py` (20 tests), plus a live-server check:
`/api/status` → 401 without a key, 401 with a wrong key, 200 with the key;
`/health`, `/ready` and `/static/...` stay public.

---

## 3. HIGH fixes

### 3.1 HTTP security stack
`RateLimitMiddleware` (fixed window, write budget = quarter, `429` +
`Retry-After`), `BodySizeLimitMiddleware` (`413`), `SecurityHeadersMiddleware`
(nosniff, DENY framing, referrer policy, permissions policy, COOP/CORP, strict
CSP, `no-store` on `/api`, HSTS behind TLS), optional CORS allow-list and
TrustedHost.

**Side effect found and fixed:** the new CSP blocked the dashboard's CDN script
(`https://unpkg.com/lightweight-charts@4.1.3`). The library is now vendored at
`dashboard/vendor/lightweight-charts.standalone.production.js` (SHA-256 in that
directory's README) and served from `/static/vendor/...`. Verified in headless
Chrome: every panel renders, 7 canvases, zero JavaScript errors.

### 3.2 Stale-data rejection
`RiskContext.bar_age_minutes` and `.quote_age_minutes`; gate checks `DATA_FRESH`
(limit = `MAX_DATA_AGE_MULTIPLE` × timeframe) and `QUOTE_FRESH`
(`MAX_QUOTE_AGE_MINUTES`). The paper service measures the newest stored bar for
**non-synthetic** feeds; a synthetic feed is exempt because it is explicitly
labelled simulation, not market data. The broker path measures quote age on
every submission.

### 3.3 Weekly loss, drawdown and loss-streak limits
New settings `WEEKLY_LOSS_LIMIT_PCT`, `MAX_DRAWDOWN_PCT`,
`MAX_CONSECUTIVE_LOSSES`; new gate checks `WEEKLY_LOSS_LIMIT`, `MAX_DRAWDOWN`,
`CONSECUTIVE_LOSSES`. Data comes from the reconciled ledger
(`PositionTracker.week_to_date`, `.consecutive_losses`) for a broker, and from
the paper ledger for paper trading — never from strategy state.

### 3.4 Concurrent candle sync
`upsert_candles` now inserts through the dialect's
`ON CONFLICT DO NOTHING (symbol, timeframe, timestamp)`; the second writer is a
no-op instead of a 500. Regression tests cover both the public function and the
helper.

### 3.5 Supply chain and version control
* `requirements.lock` pins the exact verified versions;
* the project now has its own git repository with a baseline checkpoint, so
  changes are reversible and the home-directory repo is no longer the only
  history (it still exists; nothing was deleted).

---

## 4. MEDIUM fixes

| Fix | Where |
|---|---|
| Currency/correlation concentration | `CURRENCY_CONCENTRATION` check, `MAX_POSITIONS_PER_CURRENCY` |
| Readiness + metrics + consolidated status | `app/api/routes_system.py` |
| Correlation ids in every log line | `app/observability/logging.py`, `app/security.py` |
| Telegram monitoring (12 events, monitoring-only, redacted, rate-limited, never fatal) | `app/observability/notifications.py` |
| Structured events for orders, rejections, kill switch, connection failures, data failures, paper open/close | engine, paper service, market-data service, autotrader route |
| Per-broker authorisation (`permits_broker`, `deny_reason`) | `app/execution/authorisation.py`, `_targets()` |
| Hardened Dockerfile, production compose, nginx config, backup/restore/health scripts | root, `deploy/`, `scripts/` |
| Dashboard safety banner + kill-switch badge + API-key prompt | `dashboard/index.html` |

---

## 5. Tests changed (and why)

1. `tests/test_execution.py::test_dual_execution_is_opt_in` — built one config
   for the engine and another for the cTrader adapter. The engine now validates
   per-broker permission from **its own** configuration (defence in depth), so
   the test was aligned to a single process configuration, which is what a real
   deployment uses.
2. `tests/test_ctrader_execution_transport.py::test_live_accounts_are_refused` —
   the configuration layer now refuses a live cTrader account before the backend
   is constructed. The test mutates the built config so it still proves the
   backend's own guard (neither layer is load-bearing alone).
3. `tests/test_autotrader_api.py` — three assertions encoded the old
   "halt needs a connection" contract. The switch is now global and persisted,
   so `/halt` works pre-connection and `halted` reflects the persisted record.
   The assertions were updated to the stronger contract; the tests still verify
   that protect/reconcile require a connection and that release needs the typed
   confirmation.

No test was deleted, skipped or weakened to accommodate a bug.

---

## 6. Files

### Modified
```
app/config.py                          new security/risk settings + startup guards
app/safety.py                          per-broker permissions, real-money flag
app/main.py                            security stack, lifespan, /ready, /metrics, /livez, /healthz, static mount
app/security.py                        (new, see below)
app/observability/logging.py           correlation ids, structured fields, log_event
app/execution/authorisation.py         independent controls, per-broker permission
app/execution/engine.py                durable control, per-broker routing, richer risk context, metrics/notifications
app/execution/tracker.py               week_to_date(), consecutive_losses()
app/execution/control.py               (new)
app/db/models.py                       ExecutionControl model
app/risk/gate.py                       weekly/drawdown/streak/freshness/concentration checks
app/paper/service.py                   risk history, freshness, notifications, metrics
app/market_data/service.py             failure notification + metric
app/market_data/storage.py             conflict-safe insert (concurrency fix)
app/api/routes_autotrader.py           global persisted halt, kill-switch snapshot, live-trading block
app/api/routes_system.py               (new)
app/observability/notifications.py     (new)
app/observability/metrics.py           (new)
dashboard/index.html                   safety banner, kill-switch badge, API-key prompt, vendored chart
tests/test_execution.py                aligned dual-execution test
 tests/test_ctrader_execution_transport.py  aligned live-account test
tests/test_autotrader_api.py           aligned kill-switch contract
tests/conftest.py                      pin API_AUTH_ENABLED/RATE_LIMIT_ENABLED for the suite
tests/test_market_data.py              concurrency regression tests
Dockerfile                             locked deps, readiness healthcheck, proxy headers
.env.example                           security + risk settings, placeholders only
```

### Created
```
app/security.py
app/execution/control.py
app/observability/metrics.py
app/observability/notifications.py
app/api/routes_system.py
migrations/versions/0005_execution_control.py
requirements.lock
docker-compose.prod.yml
deploy/nginx.conf
scripts/backup_db.sh
scripts/restore_db.sh
scripts/healthcheck.sh
dashboard/vendor/lightweight-charts.standalone.production.js
dashboard/vendor/README.md
tests/test_security.py
tests/test_authorisation.py
tests/test_risk_limits.py
tests/test_execution_control.py
tests/test_notifications.py
tests/test_system_endpoints.py
tests/test_backtest_validation.py
docs/PRODUCTION_READINESS_AUDIT.md
docs/PRODUCTION_REMEDIATION_REPORT.md
docs/SECURITY_MODEL.md
docs/TRADING_RISK_POLICY.md
docs/BROKER_ADAPTER_STATUS.md
docs/BACKTEST_VALIDATION.md
docs/DEPLOYMENT_GUIDE.md
docs/OPERATIONS_RUNBOOK.md
```

---

## 7. Database migrations

| Revision | Change |
|---|---|
| `0005` | `execution_control` (`id`, `scope` unique, `halted`, `halt_reason`, `halted_at`, `trades_today`, `day`, `updated_at`) + index on `scope` |

Applied and verified against a **temporary** database:
`DATABASE_URL=sqlite:////tmp/mig_test.db alembic upgrade head` → `alembic_version = 0005`,
table and index present. The user's existing database was not touched.
Local SQLite also creates the table through `prepare_database()` on boot.

**Production step:** `alembic upgrade head` runs in the compose command before
uvicorn starts; take a backup first (see the runbook).

---

## 8. Dependency changes

* No new runtime dependency was added. `httpx` (already required) is used by the
  notifier; `starlette` middleware classes ship with FastAPI.
* `requirements.lock` added with the exact verified versions
  (fastapi 0.165.0, starlette 1.10.0, SQLAlchemy 2.1.9, pydantic 2.14.4,
  pandas 3.1.2, numpy 2.5.5, uvicorn 0.55.0, httpx 0.29.0, websockets 17.4,
  alembic 1.20.1, psycopg 3.3.9, pytest 8.4.2).
* `lightweight-charts` 4.1.3 is vendored as a static asset (Apache-2.0), not a
  Python dependency.

---

## 9. Outstanding risks

1. Nothing has been deployed to a real Ubuntu VPS; TLS/firewall/systemd and a
   real PostgreSQL restore are unverified.
2. `pip-audit` was not run (not installed); dependency risk is managed by
   pinning only.
3. Operator identity is one shared API key: no per-user attribution.
4. The rate limiter and the execution engine are single-process; do not run
   multiple uvicorn workers.
5. Slippage and swap are not modelled in the paper ledger.
6. **The Docker image build was not verified here.** Pulling `node:22-alpine`
   failed twice with a registry TLS handshake timeout (sandbox network), which
   is an environment limitation, not a Dockerfile error: `docker compose config`
   validates and the same `npm ci && npm run build` steps succeed locally.
   Build it once on the target host before relying on it.
6. MT5 native/bridge and the cTrader orders-scope transport remain unverified
   against real servers (by design: no live approvals were used).

---

## 10. External services requiring credentials or approval

| Service | Credential / approval | Needed for | Status |
|---|---|---|---|
| cTrader Open API (read-only) | client id + secret + access token, `CTRADER_API_APPROVED`, symbol ids | real trendbars | Configured locally; **not called during this audit** |
| cTrader Open API (orders scope) | separate Spotware/broker approval | real cTrader orders | **Not obtained** — `CTRADER_EXECUTION_ENABLED=false` |
| MT5 | login/password/server, or the MQL5 bridge URL+token | real MT5 orders | **Not configured for real** — `MT5_SIMULATED=true` |
| Telegram | bot token + chat id | monitoring | Optional; disabled by default |
| Ubuntu VPS + DNS + TLS certificate | SSH access, domain | deployment | **Not provisioned in this audit** |

---

## 11. Manual tasks remaining

1. Provision the staging VPS, DNS and certificate; follow the deployment guide.
2. Generate and store a production `API_KEY` in a password manager, put it in
   `.env.production`, and set `ALLOWED_HOSTS`.
3. Create the PostgreSQL backup cron entry and prove a restore.
4. Add CI (lint, tests, `pip-audit`, `docker build`).
5. Decide whether per-user authentication is required before multi-operator use.
6. Re-verify the cTrader read-only transport when credentials next rotate
   (`python scripts/verify_ctrader.py`, read-only).

---

## 13. Operator console (React + Vite)

### 13.1 What was built

A React 19 + Vite console in `frontend/`, served by FastAPI at **`/app`**. When
the bundle exists, **`/` redirects to it** and `/console` is an alias; the
original single-file dashboard remains at **`/dashboard`** and `/` falls back to
it when no bundle was built. (The first delivery only mounted `/app`, so an
operator opening `/` still saw the old dashboard — fixed after feedback.)

* 16 workspaces: Overview, Market intelligence, Live market, Signals, Strategy
  centre, Automated trading, Trade terminal, Brokers, Accounts, Risk,
  Backtesting, Analytics, Economic calendar, Notifications, Activity & audit,
  Settings.
* One `lib/api.js` wrapper: same-origin fetch, `X-API-Key` from
  `sessionStorage`, typed errors, and `401 -> AuthRequiredError` so the shell can
  prompt instead of showing a broken page.
* `components/SafetyPanel.jsx` renders `/api/status` (environment, mode, live
  authorisation, execution layer, kill switch, data freshness, risk policy). If
  status cannot be read it says so and instructs the operator to treat the
deployment as halted.
* A candlestick chart drawn as SVG (exact OHLC, EMA overlays, entry/stop/target
  lines) so no charting dependency can interpolate a price the API never sent.

### 13.2 Deliberate omissions (the prototype had them; the backend does not)

| Prototype element | Decision |
|---|---|
| Broker login / client-id / token fields | **Removed.** Credentials belong in the server environment; a browser form would either be fake or a secret leak. The page shows adapter status and says where credentials live. |
| Strategy enable/disable toggles | **Removed.** The API has no route that changes strategy state; a toggle would lie. Implemented strategy and unimplemented concepts are separated explicitly. |
| Editable risk limits | **Removed.** Risk limits are server config; the page reports them read-only and explains that loosening one is a reviewed code change. |
| "Simulate signal" / "simulate tick" buttons that fabricate data | **Removed.** The real `/api/analysis/scan`, `/api/paper/tick` and `/api/backtests` are wired instead. |
| Economic calendar with dates and forecasts | Kept as **static placeholders**, labelled `SAMPLE DATA`, because the backend has no calendar provider. |
| Kill switch that only changes local state | **Replaced** with the persisted server switch (`POST /api/autotrader/halt` / `release`), gated on the server's `controls` flags and a typed confirmation. |

### 13.3 Safety properties verified

* Shell and static assets are public; every `/api` route still returns `401`
  without a key (asserted by `tests/test_console.py`).
* With `API_AUTH_ENABLED=true`, headless Chrome showed: key modal, fail-closed
  banner before the key, key accepted, real data loaded, `API AUTH: REQUIRED`
  displayed, **key absent from the DOM**, zero console errors.
* Without auth, all 16 pages rendered (scripted click-through) with **zero console
  errors**, and the safety strip showed the server's real posture
  (`API AUTH: DISABLED (LOCAL DEV)`, `DATA: synthetic · SIMULATED`).
* The console is served with a **stricter CSP** than the legacy dashboard:
  `script-src 'self'` (no `unsafe-inline`) because the bundle contains no
  inline script. A regression test asserts both policies.
* The build is 868 KB on disk (241 KB gzip); `frontend/dist` and
  `frontend/node_modules` are git-ignored and produced by the Docker Node stage.

### 13.4 Files

```
frontend/package.json, package-lock.json, vite.config.js, tailwind.config.js,
frontend/postcss.config.js, frontend/index.html, frontend/README.md
frontend/src/main.jsx, App.jsx, index.css
frontend/src/lib/{api,hooks,format,sessionLog}.js
frontend/src/components/{ui,charts,SafetyPanel}.jsx
frontend/src/pages/{Overview,Intelligence,LiveMarket,Signals,Strategies,Automation,
  Terminal,Brokers,Accounts,Risk,Backtesting,Analytics,CalendarPage,Notifications,
  Logs,Settings}.jsx
tests/test_console.py
```

Modified for the console: `app/main.py` (mount `/app`, index entry), 
`app/security.py` (`/app/*` public), `Dockerfile` (Node build stage), 
`.dockerignore`, `.gitignore`, `README.md`, `docs/DEPLOYMENT_GUIDE.md`,
`docs/SECURITY_MODEL.md`, `docs/OPERATIONS_RUNBOOK.md`.

---

## 12. Environmental side effects (disclosed)

1. **Local database schema.** Importing the application during verification ran
   `prepare_database()`, which created the new `execution_control` table in the
   local `forex_autobot.db`. No existing table, candle, signal, paper row or
   backtest was modified or deleted (verified by row counts before/after).
   The single control row is `halted = 0` (released), which is functionally the
   same as no row at all.
2. **Temporary databases.** Migrations, backups, restores, the dashboard check
   and the authentication check ran against throwaway databases under `/tmp`.
   No destructive migration was executed against the user's database.
3. **`.env` was read, never written.** Only the *names* of the safety flags were
   inspected to confirm the posture; no value was printed, changed or copied.
4. **Synthetic demo servers only.** The MT5 and cTrader adapters used the
   in-memory simulated backends. No broker socket was opened and no order was
   sent anywhere.
