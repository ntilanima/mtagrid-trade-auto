# MtaaGrid Auto — Frontend Settings Centre Implementation

**Date:** 2026-12-03
**Branch:** `feature/settings-centre`
**Baseline:** `58977a3` (380 tests) → **407 tests passing** after this work.
**Safety posture throughout:** `TRADING_MODE=paper`, `LIVE_TRADING_ENABLED=false`,
`EXECUTION_ENABLED=false`, `MT5_SIMULATED=true`, `CTRADER_EXECUTION_ENABLED=false`,
`HYBRID_DUAL_EXECUTION=false`. No broker order was placed at any point.

---

## 1. Features implemented

### 1.1 Backend configuration service (`app/runtime_config/`)

| Piece | Responsibility |
|---|---|
| `schema.py` | pydantic models for 8 groups; one definition drives validation **and** the UI metadata (label, help, bounds, unit, restart/reconnect flags) |
| `store.py` | `app_settings` (JSON per group + version) and `settings_audit` (append-only, redacted) |
| `service.py` | resolve → validate (including cross-group rules) → persist → audit → apply to the live process |

Precedence is one-way: **deployment `.env` is the ceiling; a runtime value may
only move inside it.** Safety controls and credentials are not in the schema.

### 1.2 API (`app/api/routes_settings.py`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/settings` | full document + field metadata + locked posture + broker credential status |
| GET | `/api/settings/effective` | values only (section keyed) |
| GET | `/api/settings/sections` | section index |
| PUT | `/api/settings/{section}` | partial update, validated, audited, applied |
| POST | `/api/settings/{section}/reset` | restore documented defaults for one group |
| GET | `/api/settings/audit` | redacted change history |
| POST | `/api/settings/notifications/test` | one monitoring message; cannot trade |
| POST | `/api/settings/brokers/{broker}/test` | connect → read account → disconnect; `orders_sent: 0` |

All are `/api/*`, so the API-key middleware and rate limiter apply unchanged.

### 1.3 Settings groups and what each one really controls

| Group | Fields | Applied |
|---|---|---|
| `general` | app display name, display currency, default symbol/timeframe, watchlist, refresh interval, time zone, simulated banners | live (display + defaults) |
| `risk` | risk/trade, daily/weekly/**monthly** loss, **max drawdown**, **consecutive losses**, daily trades, open positions, **positions per symbol**, correlated positions, total open risk, spread, min R:R, max lots, quote age | live, enforced by `app/risk/gate.py` |
| `strategy` | 13 real `EmaTrendConfig` parameters (EMA/RSI/ADX/ATR/pullback/stop/target) | live for new signals |
| `market_data` | provider, history bars, max bar age, **missing-candle policy** | live |
| `sessions` | enforce, sessions, trading days, UTC window, weekend block | live when `enforce` is on (off by default) |
| `routing` | research_only / mt5_only / ctrader_only / hybrid primary×2 | persisted; **reconnect** flagged |
| `notifications` | master switch + 12 per-event toggles | live (delivery only, never trading) |
| `restrictions` | pause order submission | live (stop-only switch) |

### 1.4 New enforcement (so no control is cosmetic)

* `MONTHLY_LOSS_LIMIT`, `MAX_POSITIONS_PER_SYMBOL`, `TRADING_SESSION`,
  `DATA_GAPS` checks in the risk gate, wired from the paper ledger, the broker
  tracker and the runtime policy.
* Engine refuses with `EXECUTION_PAUSED` when the runtime pause is on, and with
  `RESEARCH_ONLY` when routing is research-only.
* `build_strategy()` constructs the strategy from the saved parameters; the
  paper engine and analysis use it.
* Notifier honours the enabled/event selection. A disabled channel or an
  unselected event is a no-op, never a trading side effect.

### 1.5 Frontend (React)

`Settings` now opens a 12-tab centre (`frontend/src/pages/settings/`):

General · Broker connections · Account management · Trading mode · Broker
routing · Risk management · Strategy configuration · Market data · Trading
sessions · Execution permissions · Notifications · Security & audit.

UX details: labels come from the backend, per-field help, inline validation
messages mapped to the offending input, unsaved-change badge plus a guard before
switching tabs, save/cancel/restore-defaults, search, advanced toggle,
`restart`/`reconnect` badges, toasts, loading states, responsive grid (1/2/3
columns), and a sticky save bar. Risk and Strategy pages link straight here.

---

## 2. Files changed

### New
```
app/runtime_config/__init__.py
app/runtime_config/schema.py
app/runtime_config/store.py
app/runtime_config/service.py
app/api/routes_settings.py
app/strategies/factory.py
migrations/versions/0006_runtime_settings.py
tests/test_settings_api.py                     (27 tests)
frontend/src/components/settings/Field.jsx
frontend/src/pages/settings/SectionForm.jsx
frontend/src/pages/settings/SettingsCentre.jsx
frontend/src/pages/settings/panels.jsx
docs/FRONTEND_SETTINGS_AUDIT.md
docs/FRONTEND_SETTINGS_IMPLEMENTATION.md
docs/SETTINGS_USER_GUIDE.md
```

### Modified
```
app/config.py                    monthly_loss_limit_pct, max_positions_per_symbol (+validators, risk_policy)
app/db/models.py                 AppSetting, SettingsAudit
app/main.py                      mount /api/settings, load runtime settings at startup
app/risk/gate.py                 monthly/session/per-symbol/gap checks
app/execution/engine.py          pause + research-only refusals, monthly/ per-symbol context
app/execution/tracker.py         month_to_date()
app/paper/service.py             strategy factory, session/gap/month context, history_bars default
app/observability/notifications.py  runtime event policy
app/api/routes_system.py         month figure in the status summary
dashboard/index.html             (unchanged this phase)
frontend/src/lib/api.js          put() + errors[] + settings endpoints
frontend/src/pages/Settings.jsx  delegates to SettingsCentre
frontend/src/pages/Risk.jsx      "Open settings" link
frontend/src/pages/Strategies.jsx "Configure in settings" link
```

---

## 3. Database changes

| Revision | Change |
|---|---|
| `0006` | `app_settings(key PK, value JSON, version, updated_at, updated_by)`; `settings_audit(id, setting, old_value JSON, new_value JSON, actor, source, validation, detail, created_at)` + indexes |

Applied to a temporary database and verified (`alembic upgrade head` → `0006`).
No existing table was altered; no user data was touched.

---

## 4. Tests performed

```
$ python -m pytest -q
407 passed, 1 warning in 33.22s
```

New coverage (`tests/test_settings_api.py`, 27 tests): read the document and its
metadata; locked posture; update + persistence (DB row and a fresh resolver);
partial update; reset; out-of-range rejection; cross-group rules (daily ≤ weekly
≤ monthly, per-trade ≤ open risk, R:R vs strategy target, watchlist consistency);
safety keys absent from the schema; strategy cross-field validation; unknown
section 404; routing refused for an unauthorised broker; provider refusal;
API-key enforcement; secrets never returned and masked; audit records accepts and
rejections; notification test cannot trade; broker test reports `orders_sent: 0`;
runtime risk limits change gate outcomes; monthly limit and per-symbol cap;
session filter off by default and enforced when on; gap policy; pause stops the
engine but cannot enable it; research-only refuses orders; strategy settings
reach `build_strategy()`; accounts stay separate; live trading impossible after
every group is changed.

Browser E2E (headless Chrome, 18 checks): settings open, 12 tabs, schema field
renders with the default, edit → save → persisted server-side, invalid value
shows an inline error and does not persist, trading mode shows live LOCKED,
broker tab documents the credential boundary with no password field, connection
test reports `orders_sent 0`, audit shows the change, value survives a reload,
zero console errors.

---

## 5. Settings that need a restart

None of the eight groups require a restart today. `pending.restart` exists and is
surfaced, so a future field can be marked `requires_restart=True` without a UI
change. (Paper starting balance and account currency are deliberately **not**
editable: they belong to a ledger, not a preference.)

## 6. Settings that need a broker reconnect

| Setting | Effect |
|---|---|
| `routing.mode` | persisted and applied to `settings.broker_routing`/`hybrid_primary`; a connected engine keeps its adapters until it is disconnected and reconnected |
| `market_data.provider` | new provider is used by the next `MarketDataService`; a long-lived instance keeps the old one |

Both are flagged in the UI and in `GET /api/settings → pending.reconnect`.

---

## 7. Security considerations

1. **Credentials are not in the schema.** No password, secret or token field
exists in the document, the UI, or the audit. Broker tests use the server's own
credentials and return only masked identity plus `orders_sent: 0`.
2. **Runtime cannot widen authority.** There is no field that enables execution,
live trading, dual execution or an adapter. `restrictions.paused` and
`routing.research_only` can only stop orders.
3. **Validation is server-side twice** (pydantic bounds/types + cross-group
rules), so a request that bypasses the UI still cannot store an unsafe value.
4. **Audit is redacted** before the row is written; secret-like keys become
`***REDACTED***`.
5. **Auth/rate limits** come from the existing middleware; `APP_ENV` staging or
production refuses to start without auth.
6. **Path collision avoided:** the section is named `restrictions` because the
safety middleware refuses any URL containing an `execution` segment. The guard
was not weakened.
7. **A failed settings load** logs and falls back to deployment defaults; a
failed enforcement read cannot enable anything.

---

## 8. How to operate each section

Open **Settings** in the console (or `/app/` → Settings). Each tab loads the
current values from the server.

1. **General** — display name, display currency, default symbol/timeframe,
   watchlist (the default symbol must be in it), refresh interval, time zone.
   Save applies immediately; these are presentation preferences only.
2. **Broker connections** — presence of credentials, masked login/account,
   environment, token expiry, and **Test connection**. Credentials are rotated in
   `.env` + restart; the UI never accepts them.
3. **Account management** — the paper ledger and any connected broker account,
   shown side by side and never merged. Read-only by design.
4. **Trading mode** — the deployment's mode and why live is locked. No control.
5. **Broker routing** — choose research-only / MT5 / cTrader / hybrid primary.
   cTrader options are refused unless the deployment authorises them.
6. **Risk management** — every money limit, with bounds. `Restore defaults`
   returns to 0.25% / 1.0% / 3% / 8%.
7. **Strategy configuration** — the 13 parameters the implemented strategy reads.
   Open positions keep their stored stop/target; changes affect new signals.
8. **Market data** — provider, history bars, max age, missing-candle policy, plus
   a live quality panel and a sync button.
9. **Trading sessions** — off by default. Turn on enforcement, pick sessions,
   days and a UTC window.
10. **Execution permissions** — the permission matrix plus one stop-only switch.
11. **Notifications** — master switch, per-event selection, and a test message.
12. **Security & audit** — auth posture, settings version, and the redacted change
    history.

---

## 9. Known limitations

1. **No per-user identity.** One shared API key labels changes `api-key` or
   `local-operator`; multi-operator attribution needs an identity provider.
2. **Credentials remain deployment-managed** (rationale in the audit, §7.1).
3. **Routing changes need a reconnect**; the console does not reconnect an engine
   automatically.
4. **Session windows are UTC** and use fixed session spans; a true exchange
   calendar (holidays, DST per venue) is not modelled.
5. **`display_currency` is formatting only** — no FX conversion of balances.
6. **Settings are single-process state.** One uvicorn worker is required, as
   documented for the execution engine.
