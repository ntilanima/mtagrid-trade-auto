# MtaaGrid Auto — Production Readiness Audit

**Audit date:** 2026-12-03
**Commit audited:** `4b1a281` (baseline checkpoint) plus the remediation in this working tree
**Roles applied:** quantitative trading systems architect, Python backend engineer, trading-infrastructure and security engineer, QA automation, DevOps

---

## 0. Executive summary

MtaaGrid Auto is a FastAPI + SQLAlchemy research, backtesting and paper-trading
platform with an **opt-in, gated** MT5/cTrader execution layer. Contrary to the
expectation set by the brief, the repository was already substantially more
mature than a prototype: broker adapters existed behind a single interface,
idempotency was persisted before submission, a risk gate was shared by the paper
and backtest paths, and 293 tests passed at baseline.

It was **not** production-ready. The audit found one critical restart-safety
defect, missing security controls on the HTTP surface, and several
risk-management gaps. All CRITICAL and HIGH findings are remediated in this
change set; the remainder are documented with explicit owners.

**Verdict: B — DEVELOPMENT READY (paper/demo).** The security, deployment and
recovery controls of a production deployment are now implemented and tested,
but they have not been exercised on a real Ubuntu VPS, and live trading remains
disabled and unauthorised (see §12).

| Area | Baseline | After remediation |
|---|---|---|
| Test suite | 293 passing | 377 passing |
| Kill switch survives restart | **No** | Yes (persisted, fail-closed) |
| Daily trade cap survives restart | **No** | Yes (persisted) |
| HTTP authentication | **None** | API key, constant-time, mandatory outside dev |
| Rate limiting / security headers / CSP | **None** | Enforced server-side |
| Stale-data rejection | **No** | Enforced (bar age + quote age) |
| Weekly / drawdown / streak limits | **No** | Enforced |
| Telegram monitoring | Config placeholders only | Implemented, monitoring-only |
| Migrations | 0001–0004 | 0001–0005 (+`execution_control`) |
| Deployment assets | Basic Dockerfile | Hardened Dockerfile, prod compose, nginx, backup/restore/health scripts |
| Version control | Repo rooted at `~` | Project-level repo + checkpoint |
| Operator UI | One vanilla HTML file | React/Vite console at `/app`, legacy dashboard kept at `/` |

---

## 1. Existing architecture (verified by inspection)

```
HTTP (FastAPI) → app/api/routes_*  →  market_data / risk / paper / execution
                                            │
                     strategies/ema_trend → execution/engine.py → broker/{mt5,ctrader}
                                            │                     │
                       execution/state.py (idempotency)   execution/tracker.py (reconciled P&L)
```

* **Entry points:** `app/main.py:create_app()` (module-level `app`), `uvicorn app.main:app`.
* **Configuration:** `app/config.py` — pydantic-settings, `.env` + environment,
  `SecretStr` for every credential, fail-closed model validators.
* **Persistence:** SQLAlchemy 2 models (`app/db/models.py`), Alembic 0001–0005;
  SQLite locally (WAL, FK ON, busy_timeout), PostgreSQL in production.
* **Broker surface:** `app/broker/base.py:BrokerAdapter` — connection, account,
  instruments, quotes, positions, pending orders, submit/modify/close/cancel,
  order result, reconciliation.
* **Strategy:** `EmaTrendStrategy` (EMA 50/200 + RSI(14) + ADX(14), 1.5×ATR stop,
  2R target) evaluated by index, so a bar-by-bar backtest cannot look ahead.
* **Market data:** provider factory (`synthetic`, `ctrader` read-only), quality
  module, storage that refuses to mix synthetic and real series.
* **Paper trading:** `PaperTradingService` — independent ledger, spread +
  commission, every row and response labelled `PAPER`.
* **Execution:** `ExecutionEngine` — routing, per-broker price rebasing,
  per-broker risk, persistent idempotency keys, kill switch, protective
  management, reconciliation.
* **Observability:** JSON logs with redaction, `/health`, `/ready`, `/metrics`,
  `/api/status`, correlation ids, Telegram notifications.
* **Dashboard:** one static HTML file (no build step); it displays the server's
  verdict and enforces nothing.

---

## 2. Verified capabilities

| Capability | Evidence |
|---|---|
| Live trading is impossible by configuration | `Settings` validators reject `LIVE_TRADING_ENABLED`/`EXECUTION_ENABLED`; `tests/test_safety.py`; `test_live_trading_cannot_execute_when_disabled` |
| Order submission is gated on the opt-in layer | `ExecutionAuthorisation.require()`, engine raises, API 403 |
| cTrader execution needs its own approval **and** switch | adapter ctor + `permits_broker()`, `test_ctrader_execution_disabled_prevents_ctrader_submissions` |
| MT5 simulated terminal never opens a socket | `SimulatedMT5Backend`, `test_mt5_simulation_mode_cannot_reach_a_real_broker` |
| Hybrid dual execution is opt-in only | `_targets()`, `test_hybrid_dual_execution_disabled_prevents_duplicate_orders` |
| Idempotency survives restart | unique `(broker, client_order_id)` committed before submission |
| A broker timeout is never blindly retried | reservation stays `reserved`; `test_a_broker_failure_is_not_blindly_retried` |
| A protective stop is mandatory | `OrderRequest.__post_init__`; `test_a_missing_stop_loss_is_unrepresentable` |
| Sizing respects broker contract specs | `InstrumentSpec.normalise_volume` floors to step, returns 0 below minimum |
| Risk budget includes spread + commission | `PositionSize.planned_loss`; `risk_budget_breaches == 0` in backtests |
| No look-ahead in the backtest | signal on closed bar `i`, fill at `open[i+1]` |
| Intrabar ambiguity resolved conservatively | stop assumed first |
| Synthetic data is always labelled | `is_synthetic` column, source badge, `test_ctrader_mock_is_labelled_simulated` |
| Secrets redacted from logs | `RedactionFilter`, `test_scrub_text_redacts_credentials` |
| No secret in an API response | `test_no_secret_appears_in_a_public_response` |

---

## 3. Findings register

Severity: CRITICAL = can lose money or re-arm trading unintentionally;
HIGH = exploitable or materially unsafe; MEDIUM = operational weakness;
LOW = hygiene.

| # | Finding | Severity | Status |
|---|---|---|---|
| 1 | Kill switch and daily trade counter were process-local: a restart re-armed trading and reset `MAX_DAILY_TRADES` (demonstrated: `halted=False` on a new engine) | **CRITICAL** | Fixed — `execution_control` table, fail-closed load |
| 2 | No authentication on any endpoint; `POST /api/autotrader/*` anonymously callable | **CRITICAL** | Fixed — API key middleware, constant-time compare, mandatory outside dev |
| 3 | `development`-shaped configuration could be served on a public host (no startup guard) | **CRITICAL** | Fixed — `APP_ENV=staging/production` refuses to start unhardened |
| 4 | No rate limiting, security headers, CSP, CORS policy or body cap | HIGH | Fixed — `app/security.py` stack |
| 5 | No stale-data rejection: a stalled feed could still produce a signal | HIGH | Fixed — `DATA_FRESH` / `QUOTE_FRESH` |
| 6 | No weekly loss limit, drawdown breaker or consecutive-loss protection | HIGH | Fixed — new gate checks |
| 7 | Concurrent candle syncs raised `IntegrityError` (the dashboard fires parallel requests; reproduced) | HIGH | Fixed — `ON CONFLICT DO NOTHING` + regression test |
| 8 | Dependencies unpinned (`>=` ranges only) | HIGH (supply chain) | Mitigated — `requirements.lock` |
| 9 | Git repository rooted at the home directory (one `git add .` would stage `~/.env`) | HIGH | Mitigated — project-level repo + checkpoint |
| 10 | No currency-concentration/correlation control | MEDIUM | Fixed — `CURRENCY_CONCENTRATION` |
| 11 | Telegram was configuration-only (no code) | MEDIUM | Fixed — 12 events, monitoring-only |
| 12 | No readiness probe, metrics or consolidated status | MEDIUM | Fixed — `/ready`, `/metrics`, `/api/status` |
| 13 | No correlation ids in logs | MEDIUM | Fixed — `X-Request-ID` |
| 14 | No production compose, reverse proxy, backup/restore/health scripts | MEDIUM | Fixed |
| 15 | Dashboard loaded a third-party CDN script | MEDIUM | Fixed — vendored, strict CSP verified in a real browser |
| 16 | No `X-Forwarded-*` trust policy | LOW | Fixed — `TRUST_FORWARDED_HEADERS` (default off) |
| 17 | `/api/meta` exposes provider/account configuration | LOW | Accepted — no credentials; documented |
| 18 | Rate limiter is process-local (no Redis) | LOW | Documented — required for >1 replica |
| 19 | No Prometheus endpoint | LOW | Deferred |
| 20 | SQLite is used locally; production needs PostgreSQL | MEDIUM | Enforced by the `APP_ENV` guard; documented migration path |

---

## 4. Security vulnerabilities

### 4.1 CRITICAL — anonymous control surface
Every route was open. On a host reachable by anything other than the operator,
anyone could call `POST /api/autotrader/connect`, `/halt`, `/release`, `/protect`,
`/reconcile`, and drive the execution engine (demo-gated, but still a control
surface) or burn CPU with backtests.

**Remediation.** `AuthenticationMiddleware` requires `X-API-Key` (or
`Authorization: Bearer`) on everything except `/`, `/health`, `/healthz`,
`/livez`, `/ready`, `/favicon.ico` and `/static/*`. Comparison is
`hmac.compare_digest` over the current and (optional) rotating key. A missing
key returns `401 AUTH_REQUIRED`; a wrong one `401 AUTH_INVALID`; neither
reveals the expected value. `APP_ENV=staging|production` refuses to start unless
auth, rate limiting, security headers, `ALLOWED_HOSTS` and PostgreSQL are set.

### 4.2 HIGH — no brute-force or flood protection
The API had no per-client budget. Now `RateLimitMiddleware` enforces a fixed
window per client, with a quarter-size budget for writes, `429` and `Retry-After`.
`MAX_REQUEST_BYTES` caps bodies (`413`) before parsing.

### 4.3 HIGH — browser hardening absent
Now: `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`,
`Permissions-Policy`, COOP/CORP, a strict CSP (`script-src 'self'
'unsafe-inline'`), `Cache-Control: no-store` on `/api`, and HSTS behind TLS.
The CSP immediately caught a real issue: the dashboard loaded
`lightweight-charts` from `unpkg.com`. The library is now **vendored**
(`dashboard/vendor/`, SHA-256 recorded) so the browser makes no third-party
request.

### 4.4 MEDIUM — secrets hygiene
Already strong (`SecretStr`, redaction filter). Verified additionally that
`/health`, `/ready`, `/metrics`, `/api/meta` and `/api/status` never echo a
configured token, client secret or MT5 password. Tournament risk remains:
an operator can still paste a secret into `.env` on a shared host — mitigated by
file permissions and the runbook.

### 4.5 MEDIUM — CORS/CSRF
No cookie or browser-session authentication is used, so classic CSRF does not
apply; the API key is sent explicitly per request and is never stored in a
cookie. CORS is now an explicit allow-list (`CORS_ALLOWED_ORIGINS`), wildcards
are refused outside development, and `allow_credentials=False`.

### 4.6 LOW — dependency posture
`requirements.txt` keeps ranges for humans; `requirements.lock` pins the exact
verified set (Python 3.13). No CVE scan was run in this environment (no
`pip-audit` installed, and installing one is out of scope); this is recorded as
an outstanding item rather than claimed as clean.

---

## 5. Reliability weaknesses

| Weakness | Effect | Remediation |
|---|---|---|
| Kill switch in memory | Restart re-arms trading | Persisted with fail-closed load (`CONTROL_STATE_UNAVAILABLE` ⇒ halted) |
| Daily counter in memory | Restart resets the cap | Persisted counter; unreadable ⇒ submission refused |
| `IntegrityError` on parallel sync | 500 on `/api/candles`, chart blank | `ON CONFLICT DO NOTHING`; concurrent test |
| No readiness distinction | Orchestrator cannot tell "up" from "usable" | `/ready` with per-check detail, 503 when the DB is down |
| No correlation id | One request untraceable across layers | `X-Request-ID` in every log record and response |
| Notifications were config-only | Silent failures | Telegram notifier, rate-limited, never fatal |
| No connection monitor | Adapter outages invisible | `broker_connection_failure`, `market_data_failure` events; `/api/autotrader` broker section |
| Watchdog/second process | Not detected | Documented: one process owns the engine; multi-worker unsupported |

---

## 6. Financial risk-control gaps (all remediated)

| Control | Before | After |
|---|---|---|
| Risk per trade | ✅ | ✅ (cost-aware) |
| Daily loss limit | ✅ (broker-reconciled) | ✅ |
| Weekly loss limit | ❌ | ✅ `WEEKLY_LOSS_LIMIT_PCT` |
| Max drawdown | ⚠️ measured, not enforced | ✅ `MAX_DRAWDOWN_PCT` |
| Max simultaneous positions | ✅ | ✅ |
| Max open risk | ✅ | ✅ |
| Correlated/currency exposure | ❌ | ✅ `MAX_POSITIONS_PER_CURRENCY` |
| Max/min lot, broker step | ✅ | ✅ |
| Margin / free margin | ⚠️ reported, not gated | ⚠️ documented (see §11) |
| Stop-loss distance | ✅ | ✅ |
| Reward:risk | ✅ | ✅ |
| Spread allowance | ✅ | ✅ |
| Commission allowance | ✅ (in sizing) | ✅ |
| Slippage allowance | ⚠️ modelled only in fills | ⚠️ documented |
| Swap/overnight financing | ❌ | ❌ documented (paper/backtest) |
| Consecutive-loss protection | ❌ | ✅ `MAX_CONSECUTIVE_LOSSES` |
| Session restrictions | ⚠️ weekend-aware only | ⚠️ documented |
| Stale data | ❌ | ✅ bar + quote age |
| Kill switch | ⚠️ in-memory | ✅ global, persisted, pre-connect |

---

## 7. Technical debt

1. **Two order paths in one adapter file family.** `broker/ctrader.py` is
   read-only market data; `broker/ctrader_execution*.py` is the orders scope.
   Clear today, but a future contributor could add an order method to the
   read-only class. Mitigation: `SUPPORTS_ORDER_SUBMISSION = False` and a test
   that asserts the read-only adapter has no order surface.
2. **Positional-argument code in `upsert_candles`.** It relies on the frame
   column order from `normalise_candles`; a named-tuple access would be safer.
3. **`paper/service.py` is a single 500-line module.** It works and is tested,
   but sizing, fills and reporting could split into three files.
4. **Rate limiter, trade counters and engine are process-global.** One worker
   is required; documented in the deployment guide.
5. **The 18-trade NZDUSD backtest** remains insufficient evidence; see
   `docs/BACKTEST_VALIDATION.md`. No profitability claim is made anywhere.
6. **Slippage and swap** are modelled as zero in the paper/backtest ledger
   (spread and commission are modelled). Documented as a known limitation.
7. **SQLite locally / PostgreSQL in production.** Two dialects are supported,
   but only SQLite was exercised in this environment; the PostgreSQL path is
   covered by the compose healthcheck and Alembic configuration, not by an
   integration test here.
8. **`alembic.ini` still contains a placeholder URL.** Alembic overrides it
   from `settings.database_url` in `migrations/env.py`, so it is inert — but it
   is confusing and should be removed in a follow-up.

---

## 8. Production blockers (open)

| Blocker | Why it blocks "production infrastructure ready" | Owner action |
|---|---|---|
| No deployment on a real Ubuntu VPS | TLS, firewall, systemd, backup restore and monitoring are unverified on the target host | Follow `docs/DEPLOYMENT_GUIDE.md` on a staging VPS |
| PostgreSQL path never executed here | Only SQLite was run; Alembic and psycopg are configured but unproven on this change set | `docker compose -f docker-compose.prod.yml up` on a staging host |
| MT5 native/bridge backend unverified | Requires a Windows host or a live MQL5 bridge | Out of scope; demo-only simulation is what is verified |
| cTrader execution transport unverified live | Requires the orders-scope approval; only the simulated session is exercised | Keep `CTRADER_EXECUTION_ENABLED=false` |
| Operator authentication is a single shared API key | No per-user identity or audit attribution | Add an identity provider before multi-operator use |
| No automated CVE scanning | Dependency risk is managed by pinning only | Add `pip-audit` in CI |

---

## 9. Recommended remediation priority (remaining work)

1. **P0** — Deploy on a staging VPS with PostgreSQL and confirm `/ready`, a
   backup, and a restore end to end.
2. **P0** — Add CI (lint + full test suite + `pip-audit`) on every push.
3. **P1** — Per-user authentication and an audit log of who halted/released.
4. **P1** — Redis-backed rate limiting if more than one replica is ever needed.
5. **P2** — Model swap/financing and slippage in the paper ledger.
6. **P2** — Session-calendar restrictions (currently weekend-only awareness).
7. **P3** — Prometheus exporter and Grafana dashboards.

---

## 10. Method

* Repository walked file by file; every claim above was checked in code, not in
  documentation.
* Behaviours were reproduced with runnable evidence: the restart defect
  (`halted=True` before, `False` on a new engine), the concurrent-sync
  `IntegrityError` (live server log), the CSP blocking the CDN script (real
  headless Chrome).
* The full suite was executed before and after each change; regressions were
  fixed rather than accepted.
* The dashboard was exercised in headless Chrome against a live server, with
  authentication on and off.

---

## 11. Deliberately not done

* Live trading was never enabled; no real broker order was submitted.
* Broker credentials were neither read nor changed. (The local `.env` was only
  inspected for *which* safety flags are set, with values redacted.)
* No destructive database migration was run against the user's database; the
  new migration was exercised on a temporary database copy.
* Risk controls were never relaxed to make a test pass; where a test encoded an
  assumption that the new control invalidates, the test was updated to assert
  the stronger contract (and the change is listed in the remediation report).

---

## 12. Final classification

**B — DEVELOPMENT READY.**

The core product works, the safety contract is enforced in code and proven by
372 tests, and the operational scaffolding (security, readiness, metrics,
backup/restore, deployment manifests) exists. It is **not** "production
infrastructure ready" because none of that has been verified on a real host
with PostgreSQL, TLS and a supervised process, and because operator identity is
still a single shared key.

### What is verified here, precisely

| Claim | Verified? |
|---|---|
| Code implemented and unit/integration tested | **Yes** — 377 tests |
| Simulations completed (backtest, paper) | **Yes** — synthetic data only |
| Broker connectivity verified | **Only the simulated MT5 and cTrader sessions.** The read-only cTrader trendbar transport is implemented but was not called in this audit |
| Broker demo orders verified | **No** — the simulated session models fills; no demo server received an order |
| Live execution | **Not tested. Not authorised. Not possible in this build.** |
