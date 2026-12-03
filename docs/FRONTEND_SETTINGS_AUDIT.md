# MtaaGrid Auto — Frontend Settings Audit

**Date:** 2026-12-03
**Scope:** what can be configured today, what is missing, and what must change so the
operator console can manage supported settings without editing Python or `.env`.
**Baseline:** commit `58977a3` (380 tests passing). No secret value appears in this
document; only names, types and presence.

---

## 1. Method

* Walked `app/` (config, models, migrations, API, risk, strategy, execution,
  adapters) and `frontend/src` page by page.
* Started the API and exercised every settings-relevant route.
* Compared the requirement list against the code, not against the documentation.
* Every claim below is anchored to a file and line range.

---

## 2. Existing frontend architecture

| Layer | What exists |
|---|---|
| Framework | React 19 + Vite 6, Tailwind 3, `lucide-react`, `recharts` (`frontend/package.json`) |
| Shell | `src/App.jsx` — 16 workspaces, sidebar/topbar, status polling (15 s), API-key prompt |
| Data access | one wrapper `src/lib/api.js` (same-origin, `X-API-Key`, typed errors, `401 → AuthRequiredError`) |
| Hooks | `useApi` (fetch + poll + auth flag), `useLocalState` (browser preferences) |
| Settings today | `src/pages/Settings.jsx` — **read-only** server posture, a market-data sync action, and local (browser) preferences |
| Safety surface | `src/components/SafetyPanel.jsx` renders `/api/status`; control actions live in `pages/Automation.jsx` |
| Legacy UI | `dashboard/index.html` (vanilla, served at `/dashboard`) |

**Conclusion:** the console has no settings-editing capability at all. The only
state-changing calls it makes are the automation control actions and the
market-data sync.

---

## 3. Configuration inventory (deployment, `.env`)

Every field below lives in `app/config.py` (pydantic-settings) and is loaded from
the environment. **None is editable from the UI today.**

### 3.1 Safety / execution (must stay deployment-only)

| Setting | Type | Why it must not be UI-editable |
|---|---|---|
| `TRADING_MODE` | `research|paper` | deployment posture |
| `LIVE_TRADING_ENABLED` | bool (must be false) | rejected at load if true |
| `EXECUTION_ENABLED` | bool (must be false) | legacy global flag, rejected if true |
| `EXECUTION_LAYER_ENABLED` | bool | arms broker submission at all |
| `EXECUTION_ENVIRONMENT` | `demo|live` | live needs the phrase |
| `LIVE_TRADING_ACKNOWLEDGEMENT` | secret phrase | human authorisation |
| `MT5_SIMULATED` | bool | whether MT5 can reach a real terminal |
| `CTRADER_EXECUTION_ENABLED` | bool | separate orders-scope approval |
| `CTRADER_EXECUTION_SIMULATED` | bool | real vs simulated session |
| `HYBRID_DUAL_EXECUTION` | bool | duplicate-order guard |
| `BROKER_ROUTING`, `HYBRID_PRIMARY` | enum | routing authority |
| `API_AUTH_ENABLED`, `API_KEY*`, rate limits, `ALLOWED_HOSTS`, CORS | security | deployment security posture |
| `DATABASE_URL` | infrastructure | — |

### 3.2 Credentials (deployment secrets)

`CTRADER_CLIENT_ID/SECRET`, `CTRADER_ACCESS_TOKEN/REFRESH_TOKEN`, `CTRADER_ACCOUNT_ID`,
`MT5_LOGIN/PASSWORD/SERVER`, `MT5_BRIDGE_TOKEN`, `TELEGRAM_BOT_TOKEN`. They are
`SecretStr`, redacted in logs, and never returned by any endpoint.

### 3.3 Tunables that *should* be runtime-configurable

| Group | Fields |
|---|---|
| Instruments | `DEFAULT_SYMBOL`, `DEFAULT_TIMEFRAME`, `SYMBOLS`, `TIMEFRAMES` |
| Account (paper) | `ACCOUNT_CURRENCY`, `ACCOUNT_BALANCE`, `BACKTEST_STARTING_BALANCE` |
| Risk | `RISK_PER_TRADE_PCT`, `DAILY_LOSS_LIMIT_PCT`, `WEEKLY_LOSS_LIMIT_PCT`, `MAX_DRAWDOWN_PCT`, `MAX_CONSECUTIVE_LOSSES`, `MAX_DAILY_TRADES`, `MAX_OPEN_POSITIONS`, `MAX_OPEN_RISK_PCT`, `MAX_POSITIONS_PER_CURRENCY`, `MIN_REWARD_RISK`, `MAX_SPREAD_PIPS`, `MAX_DATA_AGE_MULTIPLE`, `MAX_QUOTE_AGE_MINUTES` |
| Lots | `MIN_LOT_SIZE`, `LOT_STEP`, `MAX_LOT_SIZE`, `CONTRACT_SIZE` |
| Costs | `BACKTEST_SPREAD_PIPS`, `BACKTEST_COMMISSION_PER_LOT` |
| Market data | `MARKET_DATA_PROVIDER`, `CTRADER_SYMBOL_IDS`, `CTRADER_SYMBOL_SUFFIX`, `CTRADER_RATE_LIMIT_PER_SECOND`, `CTRADER_TIMEOUT_SECONDS` |
| Static FX | `USD_JPY`, `USD_CHF`, `USD_CAD`, `USD_KES` |
| Strategy | `EmaTrendConfig` defaults in code (EMA/RSI/ADX/ATR/pullback/stop/target) — **not** in `Settings` at all |

---

## 4. Existing API capabilities

| Route | Method | Writes state? | Settings relevance |
|---|---|---|---|
| `/api/meta` | GET | no | exposes symbols/timeframes/defaults (read) |
| `/api/status` | GET | no | safety posture, risk policy, freshness (read) |
| `/api/paper/*` | GET/POST | paper ledger | tick/reset |
| `/api/market-data/sync` | POST | candles | refresh data |
| `/api/market-data/quality` | GET | no | gaps/duplicates/validation |
| `/api/analysis/*`, `/api/signals` | GET/POST | signals | scan/evaluate |
| `/api/backtests*` | GET/POST | backtest rows | research only |
| `/api/autotrader` | GET | no | brokers, positions, risk, controls |
| `/api/autotrader/{connect,disconnect,halt,release,protect,reconcile}` | POST | execution state | the **only** execution controls |
| `/api/ai/explain` | POST | no | advisory text |
| `/api/status`, `/metrics`, `/ready` | GET | no | ops |

There is **no** endpoint that reads or writes runtime configuration, no audit
trail of configuration changes, and no endpoint that reports credential presence.

---

## 5. Gaps against the requirement

| Requirement | Status before this change |
|---|---|
| General settings (name, currency, default TF, watchlist, refresh, timezone) | ❌ env-only + browser-local |
| Broker connection management | ⚠️ status only (via `/api/autotrader`), no test/reconnect per broker |
| Account management (separate paper / MT5 demo / cTrader demo) | ⚠️ paper + connected broker only |
| Trading mode page | ❌ none |
| Routing configuration | ❌ env-only |
| Risk management editing | ❌ env-only, read-only display |
| Strategy configuration | ❌ hard-coded defaults in `EmaTrendStrategy` |
| Market-data settings (provider, history, staleness policy) | ⚠️ provider env-only; no editing |
| Trading sessions | ❌ not implemented in config or gate |
| Execution permissions page | ⚠️ implied by `/api/status`, no dedicated view |
| Notification configuration | ❌ env token only, no event selection or test endpoint |
| Settings audit log | ❌ none |
| Monthly loss limit | ❌ not implemented |
| Max positions per symbol | ❌ hard-coded to 1 (`DUPLICATE_SYMBOL`) |
| Missing-candle policy | ❌ quality report only, no gate action |

---

## 6. Backend changes required

1. **Typed runtime settings schema** with metadata (min/max, editability,
   restart/reconnect requirement, sensitivity) — the UI must be generated from
   this, not from hand-written guesses.
2. **Persistence**: `app_settings` (key → JSON value, version, updated_at/by) and
   `settings_audit` (redacted old/new, actor, source, validation result).
3. **Resolver**: deployment (env) → runtime override → effective value, with a
   hard rule that a runtime value may only **narrow** authority. Safety controls
   are *not* overridable at all.
4. **Apply semantics**: dynamic fields are applied to the running process; fields
   that need a restart or a broker reconnect are persisted and flagged.
5. **Validation**: the same pydantic models validate at the API boundary and on
   load, so a request that bypasses the UI still cannot store an unsafe value.
6. **New gate capabilities** so configured values are real, not cosmetic:
   monthly loss limit, max positions per symbol, session filter,
   missing-candle policy.
7. **Strategy wiring**: build `EmaTrendStrategy` from the effective config
   (paper + analysis + backtest defaults) instead of hard-coded defaults.
8. **Notification preferences**: enable/disable and per-event selection, plus a
   test send that cannot place an order.
9. **API**: `GET /api/settings`, `PUT /api/settings/{section}`,
   `POST /api/settings/{section}/reset`, `GET /api/settings/audit`,
   `GET /api/settings/effective`, `POST /api/settings/notifications/test`,
   `POST /api/settings/brokers/{broker}/test`.
10. **Migration** `0006` for both tables.

---

## 7. Security concerns and decisions

### 7.1 Credentials must not move into the app database (decision)

The brief lists credential fields for both brokers. After inspection this was
**deliberately not implemented as a write path**, for three reasons:

1. **No encryption at rest exists today.** Storing tokens would require AES/Fernet
   (`cryptography`, not installed) plus a key which itself lives in `.env` — i.e.
   the same trust boundary as today, with an extra copy of the secret in a file
   that is backed up and copied around more often than `.env`.
2. **Adapters read `Settings`.** A vault would need every adapter to resolve
   credentials from a second source, widening the blast radius of a bug.
3. **A write-only secret endpoint is an attack surface** (CSRF-ish abuse, audit
   leakage risk) for a benefit an operator already has with SSH + `.env`.

**Instead:** the Broker Connections tab shows credential *presence* (never values),
account identity (masked), environment, token expiry, and offers
`test / reconnect / disconnect`. Rotation is documented as an `.env` change plus a
restart, and the UI says so. This satisfies “credentials protected” and
“never return secrets”, and avoids inventing an insecure secret store.

### 7.2 Runtime overrides can only narrow authority

* `execution.paused` (runtime) can stop submissions; there is no runtime flag that
  can start them.
* Routing may be selected only if the deployment already allows the target broker;
  otherwise the API refuses with a per-broker reason.
* Live trading, the execution layer, dual execution and every credential remain
  environment-only and are displayed as locked.

### 7.3 Other controls

| Concern | Control |
|---|---|
| Unauthenticated writes | routes are `/api/*`; `API_AUTH_ENABLED=true` is mandatory outside development |
| Abuse | existing rate limiter (writes get ¼ of the read budget) |
| CSRF | no cookie auth; key is sent explicitly per request |
| Injection | pydantic types + enum/length/range validation; no free-form SQL |
| Leakage | audit stores old/new values only for non-sensitive fields; secrets are recorded as `***` |
| Error messages | stable codes, no internals |
| Bypass | validation runs server-side regardless of caller |

---

## 8. Proposed implementation

```
app/runtime_config/
  schema.py     pydantic models + field metadata (bounds, flags, sections)
  store.py      app_settings / settings_audit persistence
  service.py    resolve (env → runtime), validate, apply, reset, audit
app/api/routes_settings.py
frontend/src/pages/settings/*  (12 tabs, schema-driven)
```

**Apply policy**

| Class | Examples | Behaviour |
|---|---|---|
| Dynamic | risk %, limits, strategy params, sessions, notifications, symbols | applied to the running process immediately |
| Next connection | routing, market-data provider | persisted; applied on the next adapter/provider construction, flagged `requires_reconnect` |
| Restart | paper starting balance, account currency, symbol mapping | persisted; flagged `requires_restart` |
| Locked | trading mode, live/execution flags, credentials | not in the editable schema at all |

---

## 9. Compatibility risks

| Risk | Mitigation |
|---|---|
| Mutating the global `settings` object leaks between tests | tests snapshot/restore; the resolver is also tested as a pure function |
| Lowering `max_open_positions` could reject a trade mid-run | expected behaviour; documented, and open positions are untouched |
| Strategy parameter changes affecting open trades | positions store their own SL/TP at open; changes apply to new signals only |
| Routing change while an engine is connected | flagged `requires_reconnect`; the engine keeps its adapters until reconnected |
| Existing 380 tests | new code is additive; defaults reproduce today's behaviour exactly (e.g. session filter ships **off**, `max_positions_per_symbol=1`, `missing_candle_policy=report`) |
