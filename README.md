# MtaaGrid Auto

Forex research, analysis, backtesting and **paper-trading** platform built with FastAPI,
SQLAlchemy 2, Pandas and a dependency-free HTML/JavaScript dashboard.

> **Research and simulation by default.** There is no funding or withdrawal
> capability. Broker orders exist only in the opt-in execution layer
> (`app/execution`), which is off unless `EXECUTION_LAYER_ENABLED=true` and is
> not reachable from the HTTP API. Since AM-2 **MT5 and cTrader are first-class
> in demo and in live**; what keeps real money non-accidental is the ten-condition
> conjunction (see `docs/CONSTITUTION.md` Article 1, amendments AM-1 and AM-2,
> and `docs/M9_PLAN.md`), the per-account authorisation, and — for MT5 — a second
> switch on the Windows host (`MT5_BRIDGE_ALLOW_LIVE`). A development or test
> process refuses live trading at any setting. Every simulated position and trade
> is labelled `PAPER`. See [docs/EXECUTION.md](docs/EXECUTION.md).

---

**Milestones M1–M7 are complete.** See [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md)
for what is built, what has been proven by test or drill, and the short list of
evidence that still needs a real broker account (cTrader demo credentials, a Windows
MT5 host, and a PostgreSQL server).

---

## 1. What the platform does

* Retrieves historical OHLCV candles for eight instruments — seven FX pairs and
  XAUUSD — and seven timeframes, from one minute to daily.
* Validates data (OHLC integrity, duplicates, missing bars, UTC normalisation) and
  identifies the source of every candle.
* Computes EMA 20/50/100/200, RSI 14, MACD, ATR 14, ADX 14 (+DI/−DI), Bollinger Bands,
  Stochastic RSI, average volume and confirmed support/resistance levels.
* Runs a deterministic EURUSD H1 trend-following strategy (EMA/RSI/ADX).
* Sizes positions from a risk budget and enforces hard risk limits.
* Backtests bar-by-bar without look-ahead bias, with spread, commission, gap handling
  and conservative same-bar stop assumptions.
* Simulates paper trades against stored candles and records every signal and fill.
* Reports performance metrics and exports signals as CSV.
* Serves a responsive dashboard with charts, scans, backtests and the paper account.
* Provides an **advisory** explanation layer that cannot approve or execute anything.

---

## 2. Safety contract (non-negotiable)

| Rule | Enforcement |
| --- | --- |
| Live trading conditioned, not switched | ten-condition conjunction in `Settings.live_trading_permitted`; a development/test process refuses live at any setting |
| No HTTP execution | No order, modify, close or funding route exists; middleware returns 403 |
| Gated broker execution | `app/execution` only, off by default, ledger-guarded, live behind the AM-1 conjunction |
| No duplicate orders | `(broker, client_order_id)` is reserved in the database before submission |
| No secrets in code/logs | Credentials are `SecretStr`; a logging filter redacts token-like values |
| Explicit authorization | every adapter refuses a live account unless the deployment permits live trading **and** that account is authorised |
| Research/paper separation | `signals.mode`, `paper_*` tables and `PAPER` labels |
| Synthetic data never disguised | `source` + `is_synthetic` on every candle and response |
| Fail safely | Configuration validated at startup; unsafe config aborts the process |
| Request blocking | Middleware returns 403 for `/orders`, `/execute`, `/live`, `/funding`, … |

The AI layer is deliberately downstream: it receives computed indicators, returns text,
and has `can_execute: false` and `can_approve_trades: false` in every response.

See [docs/SAFETY.md](docs/SAFETY.md) for the full threat model and review checklist.

---

## 2b. Multi-account platform (M1)

Accounts are database records, not environment variables: adding one is an API
or UI operation. See [docs/WHITEPAPER.md](docs/WHITEPAPER.md) for the product
model, [docs/CONSTITUTION.md](docs/CONSTITUTION.md) for the invariants and
[docs/ARCHITECTURE_AUDIT.md](docs/ARCHITECTURE_AUDIT.md) for the audit that
preceded this work.

* **Accounts** — `POST /api/accounts` creates one with a UUID, its own broker,
  environment (demo/live), currency, strategy, symbols and execution mode.
  Duplicate names are refused per owner scope; environment is immutable because
  it is the account's identity.
* **Credentials** — `PUT /api/accounts/{id}/credentials` stores secrets
  encrypted (Fernet) with a key that stays in the environment. No endpoint ever
  returns a value: only field names and a `****abcd` hint.
* **Scoped configuration** — `GET/PUT /api/config/{scope}/{id}/{section}` with
  precedence `global → broker → account → engine → strategy`, per-field
  provenance, preview, append-only revisions and rollback. `global` is the
  existing settings service, so there is one source of truth.
* **Live authorisation** — `POST /api/accounts/{id}/authorisation` records a
  request with an actor and a timestamp. Activation stays refused while
  `LIVE_TRADING_ENABLED` is false; the UI reports the request, not a capability.
* **Engines** — `POST /api/accounts/{id}/engine` registers the account's single
  engine (state `STOPPED`).
* **cTrader OAuth (M2)** — `GET /api/ctrader/oauth/authorisation` returns the
documented authorisation URL plus a short-lived state; `POST /api/ctrader/oauth/token`
exchanges the code, stores the encrypted token pair on *that* account and verifies the
session; `POST /api/ctrader/oauth/refresh` rotates it. No token value is ever returned.
* **Per-account reads (M2)** — `GET /api/accounts/{id}/snapshot|discovery|symbols|
candles|positions|deals|reconciliation` open the account's own read-only session.
The allow-list has no order message, `margin_free` stays unknown because
`ProtoOATrader` does not publish it, and equity is only derived when every open
position reports a P&L.
* **MT5 gateway (M3)** — the Windows host runs one terminal process per account
  (`POST /accounts/{id}` on the gateway), and the Linux app reads it through
  `GET /api/accounts/{id}/snapshot|symbols|candles|positions|deals|session` and
  `.../reconciliation`. `MT5Verifier` stores the observed balance/equity with a
  capture time; without `MT5_BRIDGE_URL`/`_TOKEN` it reports
  `MT5_GATEWAY_NOT_CONFIGURED` instead of inventing a balance. Execution for one
  account is available through `app/broker/mt5_account.py` inside the existing
  gates; M4 wires one adapter per engine.
* **Engine supervision (M4)** — `GET /api/engines` lists every engine with its
  durable state, owner, heartbeat and counters; `POST /api/engines/{id}/start|
  pause|resume|stop|restart|reconcile` controls one account's worker, and
  `POST /api/engines/emergency-stop` halts the durable kill switch and stops them
  all. Each worker runs its own loop over the account's own session, applies the
  shared risk gate against that account's broker facts, and reserves a
  deterministic `client_order_id` before the adapter is called. A restart never
  re-arms trading: engines left running are reported `STOPPED`. Isolation is one
  thread per engine today; process-per-engine is M7 (see `docs/M4_PLAN.md`).
* **Account risk (M5)** — `GET /api/accounts/{id}/risk-state` reports the account's
  durable trading day (opening balance, equity high-water, realised P&L, streak),
  the protective policies that fired, and its halt scopes;
  `GET /api/accounts/{id}/exposure` measures open notional by symbol and currency
  leg against the configured caps; `POST /api/accounts/{id}/risk-halt|risk-release`
  halt and release that account alone. Orders are sized from the broker's own
  volume grid and pip value, and seven policies (daily/weekly/monthly loss,
  drawdown, consecutive losses, stale data, lost session) pause an engine and halt
  its account without ever closing a position. See `docs/M5_PLAN.md`.
* **Command centre (M6)** — `GET /api/command-centre` returns engines, accounts,
  orders, each account's trading day and halt state, 30-day realised performance and
  the notification counters in one snapshot built only from the platform's own
  records (it never opens a broker session); `GET /api/command-centre/activity` is
  the append-only event stream, `GET /api/analytics/performance` reports realised
  metrics with unknown profits excluded (never counted as zero), and
  `POST /api/notifications/preview` renders a message without sending it. Engine and
  order events are announced through the existing monitoring-only notifier. The
  console opens on Overview (accounts, what each may do, server health) with the
  Command Centre one click away; navigation is hash-addressable (`/app/#risk`), so a
  reload or an installed shortcut lands on the page it names. See `docs/M6_PLAN.md`.
* **Production deployment (M7)** — `ENGINE_RUNNER=process` gives every engine its
  own child process (`python -m app.engines.runner --engine <id>`), which refuses to
  run without an operator `RUNNING` intent and closes its session on the way out.
  `GET /api/deployment/readiness` and `scripts/preflight.py` share one preflight
  report (database, migrations, auth, credentials, kill switch, brokers) that the
  systemd unit and the container entrypoint run before starting.
  `scripts/drill_recovery.py` and `scripts/verify_authorisation.py` prove, in
  seconds and without a broker, that a restart cannot re-arm trading and that live
  trading is refused in every layer; `scripts/soak_demo.py` exercises the
  orchestration under load. See `docs/M7_PLAN.md`.
* **Console** — Settings → *Account registry* and *Configuration centre*.

Set the credential key before storing secrets:

```bash
python -m app.credentials.cipher --generate   # put the value in .env
python -m app.credentials.cipher --fingerprint
```

---

## 3. Quick start (local, SQLite)

```bash
cd ~/Desktop/forex-autobot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # edit if needed; keep safety flags false
alembic upgrade head          # or let the app create dev tables on first run

uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

* Dashboard: <http://127.0.0.1:8000/>
* API docs: <http://127.0.0.1:8000/docs>
* Health: <http://127.0.0.1:8000/health>

The default provider is `synthetic`: deterministic generated candles for demos, tests
and UI wiring. The dashboard labels them as simulated.

### Sample calls

```bash
curl http://127.0.0.1:8000/api/meta
curl "http://127.0.0.1:8000/api/candles?symbol=EURUSD&timeframe=H1&limit=300"
curl "http://127.0.0.1:8000/api/market-data/quality?symbol=EURUSD&timeframe=H1"

curl -X POST http://127.0.0.1:8000/api/analysis/scan \
  -H 'Content-Type: application/json' \
  -d '{"timeframe":"H1","symbols":["EURUSD","GBPUSD"],"limit":400}'

curl -X POST http://127.0.0.1:8000/api/backtests \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"EURUSD","timeframe":"H1","limit":2000,"spread_pips":1.0}'

curl -X POST http://127.0.0.1:8000/api/paper/tick \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"EURUSD","timeframe":"H1","limit":400}'

curl -X POST http://127.0.0.1:8000/api/ai/explain \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"EURUSD","timeframe":"H1","limit":400}'
```

### Testing

```bash
pytest                                         # offline suite, no network
python scripts/verify_ctrader.py               # live read-only cTrader market-data check (exit 0/1)
python scripts/verify_ctrader.py --json        # machine-readable result
python scripts/ctrader_demo_verify.py          # read-only demo account + genuine EURUSD candles
python scripts/check_dashboard.py              # headless-Chrome UI smoke test (needs the API up)
python scripts/check_dashboard.py --execution-panel   # also connect -> halt -> release
```

`scripts/verify_ctrader.py` checks the safety gates, token validity, a real trendbar
fetch, the `source`/`is_synthetic` labels and the absence of any order capability — it
never writes to the database. `scripts/ctrader_demo_verify.py` additionally reads
`ProtoOATrader` + the asset list on the separate account-only channel and prints the
masked demo account, balance, currency, leverage, last sync and genuine candle summary.
Full procedure (including negative tests and HTTP checks)
is in [docs/CTRADER.md](docs/CTRADER.md#how-to-test).

`tests/test_dashboard_script.py` parses the dashboard's inline JavaScript (`node --check`
when Node.js is present) and rejects mangled template literals, because a syntax error
there leaves every panel stuck at `DATA: —` / "Loading…" with no server-side symptom.

---

## 3b. Operator console (React)

The repository ships a React 19 + Vite console in `frontend/`. When the bundle
has been built, **`/` opens it** (and `/console` is an alias); the original
single-file dashboard is always available at **`/dashboard`**. Without a build,
`/` falls back to the single-file dashboard and `/app` explains how to build the
console.

```bash
cd frontend && npm ci && npm run build   # writes frontend/dist
cd .. && .venv/bin/uvicorn app.main:app --port 8000
# open http://127.0.0.1:8000/  (console) or /dashboard (legacy)
```

For development run `npm run dev` (port 5173, Vite proxies the API to :8000).

Every figure on every page comes from the API; the console reports the server's
verdict and enforces nothing itself. It never asks for a broker credential, and
anything the backend does not serve is labelled `SAMPLE` or `NOT IMPLEMENTED`
(the economic calendar is the only such page today). See
[frontend/README.md](frontend/README.md) for the page-by-page data map.

**Accounts** keeps a display-only account switcher (paper sandbox, each connected
broker account, the locked live account). The choice is remembered in the browser
and only changes which isolated ledger is shown: it never routes an order, moves
money or falls back from one account to another.

**Broker connections** shows the verified cTrader demo account read on the
separate account-only channel (broker, masked id, DEMO, balance, currency,
equity/margin as "Unavailable" when cTrader does not publish them, leverage and
last sync). *Sync account* and *Verify market data* are explicit POSTs; reading
the page never opens a broker session, and the APIs return no token, secret or
full account id.

With `API_AUTH_ENABLED=true` the shell loads, `/api/*` answers `401`, and the
console prompts for `X-API-Key`; the key is kept in `sessionStorage` and is never
rendered into the page.

### Settings centre

**Settings** in the console is a 12-tab configuration centre backed by a
server-side runtime configuration service:

General · Broker connections · Account management · Trading mode · Broker routing ·
Risk management · Strategy configuration · Market data · Trading sessions ·
Execution permissions · Notifications · Security & audit

* Every value is validated and persisted by the API (`/api/settings`), never by
  editing Python or `.env`.
* The deployment remains the ceiling: trading mode, execution/live flags, dual
  execution and credentials are read-only, and a runtime value can only
  **restrict** behaviour.
* Changes are audited (redacted old/new values, actor, result) and appear under
  **Security & audit**.
* See [docs/SETTINGS_USER_GUIDE.md](docs/SETTINGS_USER_GUIDE.md) for each tab and
  [docs/FRONTEND_SETTINGS_IMPLEMENTATION.md](docs/FRONTEND_SETTINGS_IMPLEMENTATION.md)
  for the API, schema and limits.

---

## 4. Docker (PostgreSQL)

```bash
cp .env.example .env
docker compose up --build
```

The app container runs `alembic upgrade head` before starting Uvicorn. PostgreSQL is
bound to `127.0.0.1:5432` and the API to `127.0.0.1:8000` only. Change
`POSTGRES_PASSWORD` in the environment before any shared deployment.

---

## 5. Configuration

All settings are environment variables (see `.env.example`). Important groups:

| Group | Keys |
| --- | --- |
| Safety | `TRADING_MODE=paper`, `LIVE_TRADING_ENABLED=false`, `EXECUTION_ENABLED=false` |
| Instruments | `SYMBOLS`, `TIMEFRAMES`, `DEFAULT_SYMBOL`, `DEFAULT_TIMEFRAME` |
| Risk | `ACCOUNT_BALANCE`, `ACCOUNT_CURRENCY` (USD/KES), `BACKTEST_STARTING_BALANCE` (optional), `RISK_PER_TRADE_PCT`, `DAILY_LOSS_LIMIT_PCT`, `MAX_DAILY_TRADES`, `MAX_OPEN_POSITIONS`, `MAX_OPEN_RISK_PCT`, `MIN_REWARD_RISK`, `MAX_SPREAD_PIPS`, lot bounds |
| Sizing conversions | `USD_JPY`, `USD_CHF`, `USD_CAD`, `USD_KES` (static config values, not live quotes) |
| Data | `MARKET_DATA_PROVIDER=synthetic\|ctrader`, `BACKTEST_SPREAD_PIPS`, `BACKTEST_COMMISSION_PER_LOT` |
| cTrader | `CTRADER_API_APPROVED=false`, credentials, `CTRADER_TOKEN_EXPIRES_AT`, `CTRADER_TRANSPORT_ENABLED=false` (read-only network opt-in), `CTRADER_TRANSPORT_KIND=websocket\|socket`, `CTRADER_WS_PORT=5036`, `CTRADER_SYMBOL_IDS`, `CTRADER_RATE_LIMIT_PER_SECOND`, `CTRADER_TIMEOUT_SECONDS`, `CTRADER_MAX_RETRIES` |
| cTrader demo execution | `CTRADER_EXECUTION_ENABLED=false` (orders scope), `CTRADER_EXECUTION_SIMULATED=true`, `CTRADER_DEMO_AUTOTRADE_ENABLED=false` (signal-to-order driver, its own opt-in), `CTRADER_HEARTBEAT_SECONDS=8` |
| Infra | `DATABASE_URL`, `LOG_LEVEL`, `LOG_JSON` |

`ACCOUNT_BALANCE_KES` remains accepted as an alias for `ACCOUNT_BALANCE`.
`BACKTEST_STARTING_BALANCE` is optional and only affects simulated backtests; when it is
unset a backtest starts from `ACCOUNT_BALANCE`, so the displayed starting balance always
has a traceable source (`starting_balance_source` = `config` or `request`).

### Balances and risk budget

There are two simulated balances and they never mix:

| Balance | Owner | Where it lives |
| --- | --- | --- |
| Paper account | `POST /api/paper/*` | `paper_accounts` row, created once from `ACCOUNT_BALANCE` |
| Backtest run | `POST /api/backtests*` | `backtest_runs` / `backtest_trades` rows, one per run |

A backtest starts from `BACKTEST_STARTING_BALANCE` (or `ACCOUNT_BALANCE`, or an explicit
`starting_balance` in the request) and writes only to its own ledger: it reads no paper
balance and cannot modify `paper_accounts`. Reports return
`starting_balance`, `starting_balance_source`, `metrics.net_profit`, `metrics.final_balance`
and `metrics.return_pct`, all computed from that one number, so
`starting_balance + net_profit == final_balance` always holds.

The per-trade budget is `equity * RISK_PER_TRADE_PCT`. Sizing treats **costs as risk**: a
stop-out pays the stop distance *plus* the spread (`BACKTEST_SPREAD_PIPS`) and the
round-trip commission (`BACKTEST_COMMISSION_PER_LOT`), so those are budgeted before lots
are chosen and the stop distance is measured from the modelled fill price. The result
payload reports `sizing.planned_loss` (worst case including costs), `sizing.risk_budget`
and `sizing.max_loss_ratio`; backtest metrics add `risk_budget_per_trade`,
`largest_planned_loss`, `largest_realized_loss`, `max_planned_loss_ratio` and
`risk_budget_breaches`. Note that `risk_budget_per_trade` is the budget at the first bar
(`starting_balance * RISK_PER_TRADE_PCT`), while `max_planned_loss_ratio` compares each
planned loss with the budget actually in force at that trade
(`equity * RISK_PER_TRADE_PCT`) — so `largest_planned_loss` can sit slightly above the
initial figure without being a breach. `max_planned_loss_ratio` never exceeds 1.0 — a
trade that cannot fit inside the budget is refused (`POSITION_SIZE` / `MAX_TRADE_RISK`)
instead of being opened oversized. Only an unmodelled gap through the stop (`STOP_LOSS_GAP`) can realise
more than the planned loss, and such a run is flagged in `risk_budget_breaches`.

Database migrations:

```bash
alembic upgrade head
alembic revision --autogenerate -m "describe change"
```

On first run against an older starter database, incompatible legacy tables are renamed
to `<table>_legacy_v0` (data preserved) instead of being dropped.

---

## 6. Strategy

`ema_trend_rsi_adx` (EURUSD H1 by default, works on any supported pair/timeframe):

**BUY** — EMA50 above EMA200; price was below EMA50 within the last 8 bars and closes
back above it; RSI 14 between 50 and 68; ADX 14 ≥ 20.

**SELL** — EMA50 below EMA200; price was above EMA50 recently and closes back below it;
RSI 14 between 32 and 50; ADX 14 ≥ 20.

**Risk levels** — stop at 1.5 × ATR(14), target at 2R. Position size is derived from the
risk budget and stop distance, floored to 0.01 lots, rejected if below the minimum.

The strategy reads only bars up to the evaluation index. A dedicated test removes future
bars and asserts identical signals (no look-ahead).

Scan responses also carry a **setup score**: a weighted, multi-factor confidence in
`BUY`/`SELL`/`HOLD` together with the evidence behind it. It is an ordinal ranking,
not a probability, it never approves or sizes a trade, and it does not re-implement
the strategy's entry rules. See [docs/SCORING.md](docs/SCORING.md).

---

## 7. Backtesting methodology

* Signal on a closed bar, fill at the **next bar's open**.
* Half-spread paid on entry and exit; commission charged per lot per side.

### Walk-forward and parameter sweeps

`POST /api/backtests/sweep` backtests a grid of strategy parameters (48 combinations by
default) and ranks them in-sample by profit factor, then expectancy in R, then net
profit. `POST /api/backtests/walk-forward` selects parameters on each in-sample window and
applies them unchanged to the immediately following, untouched window, returning per-fold
results, pooled out-of-sample statistics and parameter-selection stability.

Warm-up bars are never tradeable, the in-sample window ends exactly where the test window
begins, and every fold starts from the same balance, so pooled figures are trade-level
aggregates rather than one compounded account. Both reports are simulated only and are
not written to the database.

Data sufficiency is enforced instead of quietly skipped. A sweep refuses the request
when a grid combination cannot keep 60 usable bars after its warm-up, and a walk-forward
fold must leave at least 150 usable in-sample bars after warm-up; both surface as HTTP
400. `plan_windows()` rolls forward one test window per fold by default — each training
window starts one test window later than the previous one, while every test window still
begins exactly where its own training window ends, so consecutive test windows are
adjacent and never overlap. Pass `step_bars=train_bars + test_bars` for the strictly
chained schedule, where the next training window starts exactly where the previous test
window ended, so bars that were out-of-sample once are never reused for selection.
`POST /api/backtests/walk-forward` exposes the same stride through `step_bars`.
* If a bar touches both stop and target, the **stop** is assumed first.
* A gap through the stop fills at the gap price (`STOP_LOSS_GAP`).
* Entries pass through the same risk gate as paper trading, including daily loss limit
  and trade caps. The gate returns a canonical `status`: `APPROVED`, `BLOCKED` (with the
  failing rule codes) or `NO_SIGNAL` when the strategy produced no setup at all —
  `NO_SIGNAL` is never reported as a rejection and is never labelled `SIGNAL_PRESENT`.
* Metrics include win rate, profit factor, expectancy in R, max drawdown, exposure,
  Sharpe (per-bar, annualised), CAGR and longest losing streak.

Limitations: OHLC bars cannot reveal intrabar sequencing, so results are an
approximation. Slippage beyond the modelled spread, swap, variable spread, weekend gaps
and liquidity are not modelled. Results on generated data are not evidence of
profitability.

---

## 8. Paper trading semantics

* A **PAPER account** is a normal registered trading account (`broker = paper`,
  `execution_mode = paper`) with its own virtual capital, immutable financial
  ledger, balance, equity, positions, orders, engine, risk limits and history.
  It is not the backtester and not a separate simulator. See
  [docs/PAPER_ACCOUNT.md](docs/PAPER_ACCOUNT.md).
* The virtual wallet records every movement in `paper_transactions`
  (`INITIAL_CAPITAL`, `DEPOSIT`, `WITHDRAWAL`, `ADJUSTMENT`, `TRADE_PNL`,
  `COMMISSION`, `SWAP`). Completed entries are append-only, and
  `balance == SUM(amount)` for every ledger.
* Deposits and withdrawals are **virtual**: `POST /api/paper/accounts/{id}/wallet/credit`
  and `/wallet/debit` (the path avoids the funding words the safety middleware
  refuses). Both require amount confirmation and cannot overdraw or spend margin
  reserved by open positions.
* `POST /api/paper/tick` syncs candles, manages open positions against stored bars, then
  evaluates the latest closed bar.
* Fills use the latest close ± half spread. Stops/targets are evaluated only on bars
  after the signal bar.
* Positions and trades are stored with `label = "PAPER"` and a note stating that no
  broker order exists.
* An enabled paper engine scans, applies the multi-agent/risk workflow, fills its
  own ledger, manages exits and recovers after a restart. The deployment sandbox
  remains available at `/api/paper/*`; `POST /api/paper/reset` clears its trade
  history but keeps the financial ledger and records the correction as an
  `ADJUSTMENT`.

---

## 8b. Live Trading Room

The console page `/#live-trading-room` monitors paper, MT5 demo and cTrader demo
accounts. It is read-only: it cannot submit, amend, close, pause or resume
anything.

* The durable stream is `live_trading_events` (migration `0027`). Its `id` is the
  reconnect cursor; a browser asks for events after its last id and receives
  exactly what it missed. The stream is shared by every process.
* `GET /api/trading-room/accounts`, `/accounts/{id}/snapshot`,
  `/accounts/{id}/events` and `/event-types` serve the first frame and a polling
  fallback. `GET /ws/trading-room?account_id=…&since_id=…` is the authenticated,
  account-scoped socket.
* Events are written by the component that performed the transition: engine scan
  and strategy selection, agent verdicts, the shared risk gate, order submission,
  the adapter's confirmed fill, paper-ledger opens/closes and engine recovery.
  A browser request never creates an event.
* Snapshots are account-scoped. Broker fields the broker did not report are
  `null`; a symbol with no stored candle is `unavailable`, not a made-up price.
  All-accounts mode is the stream plus per-account overview and groups money by
  currency; it does not open every broker book.
* Full protocol, event-source table, evidence and limitations:
  [docs/LIVE_TRADING_ROOM.md](docs/LIVE_TRADING_ROOM.md).

---

## 9. API surface

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/livez`, `/healthz` | liveness probes (public) |
| GET | `/ready` | readiness: database, market data, kill switch, authorisation (public) |
| GET | `/metrics` | process counters and safety gauges |
| GET | `/health` | status, safety mode, database, provider (public) |
| GET | `/api/status` | consolidated safety posture for the dashboard and ops |
| GET | `/api/meta` | instruments, timeframes, safety payload |
| GET | `/api/candles` | stored candles with source and quality metadata |
| POST | `/api/market-data/sync` | incremental fetch/upsert |
| GET | `/api/market-data/quality` | duplicates, gaps, OHLC integrity |
| GET | `/api/market-data/health` | provider status and token expiry |
| GET | `/api/analysis/indicators` | snapshot + 200-bar series |
| POST | `/api/analysis/scan` | multi-symbol scan with risk decisions |
| GET | `/api/signals` | recorded signals |
| POST | `/api/backtests` | run and persist a backtest |
| GET | `/api/backtests[/{id}]` | run summaries / full detail |
| GET | `/api/paper/account` | PAPER sandbox summary |
| GET | `/api/paper/positions`, `/trades`, `/performance` | sandbox simulation history |
| GET | `/api/paper/account/transactions` | sandbox immutable financial ledger |
| POST | `/api/paper/tick`, `/reset` | advance sandbox simulation / reset |
| GET | `/api/paper/accounts` | every registered paper account with its own money |
| GET | `/api/paper/accounts/{id}` | one paper account: balance, equity, margins, engine |
| GET | `/api/paper/accounts/{id}/positions`, `/order-book`, `/trades`, `/performance`, `/transactions`, `/reconciliation` | that account's own book and ledger |
| POST | `/api/paper/accounts/{id}/wallet/credit`, `/wallet/debit`, `/wallet/adjust` | virtual deposit, withdrawal and traceable correction |
| GET | `/api/trading-room/accounts`, `/event-types` | paper/demo accounts and lifecycle event catalogue |
| GET | `/api/trading-room/accounts/{id}/snapshot`, `/events` | account-scoped room snapshot and durable event tail |
| WS | `/ws/trading-room?account_id=…&since_id=…` | authenticated account-scoped lifecycle stream |
| GET | `/api/reports/performance` | aggregate research report |
| GET | `/api/reports/signals.csv` | CSV export |
| POST | `/api/ai/explain` | advisory market explanation |
| GET | `/api/autotrader` | accounts, positions, pending orders, ledger, warnings, controls |
| POST | `/api/autotrader/connect`, `/disconnect`, `/halt`, `/release`, `/protect`, `/reconcile` | autotrader control actions (no entry path) |

Blocked paths (`/orders`, `/execute`, `/live`, `/funding`, `/withdraw`, …) always return
HTTP 403 with code `EXECUTION_UNAVAILABLE`.

When `API_AUTH_ENABLED=true`, every `/api` route and every control action needs
`X-API-Key` (or `Authorization: Bearer`). The probes above, `/static/*` and the
console bundle at `/app/*` stay public: they carry booleans and static assets,
never account data.

---

## 10. Project layout

```
app/
  ai/               advisory explainer (no execution authority)
  api/              routers, schemas, serializers, safety middleware
  backtest/         engine + metrics
  broker/           cTrader read-only adapter + mock fallback
  db/               models, sessions, schema bootstrap
  indicators/       indicator suite
  market_data/      providers, quality, storage, sync service
  observability/    structured logging with redaction
  paper/            paper-trading simulation
  risk/             sizing + risk gate
  services/         analysis pipeline
  strategies/       strategy framework + EMA/RSI/ADX strategy
dashboard/          single-page research dashboard
migrations/         Alembic revisions
tests/              pytest suite
docs/               architecture, safety, cTrader notes
```

---

## 11. Tests

```bash
source .venv/bin/activate
pytest
```

More than 2,000 tests (2,073 collected at the last measurement). They cover indicator reference values and warm-up behaviour,
no-look-ahead guarantees, data-quality detection, storage source-mixing
protection and concurrent-sync safety, sizing maths, every risk-gate rule
(daily/weekly/drawdown/streak/concentration/freshness), backtest determinism and
conservative fills, PAPER labelling, API behaviour, authentication, rate
limiting, security headers, readiness/metrics, notifications, durable execution
control, and the twelve mandatory safety guarantees (live trading impossible,
global/cTrader execution gates, simulation-only MT5, no duplicate orders, no
blind retry after a timeout, mandatory stop loss, excessive-risk rejection,
stale-data rejection, idempotent replay, no credential fallback, restart
recovery).

---

## 12. Known limitations / next steps

* Real historical FX data requires an approved source; the built-in default provider is
  synthetic. The read-only cTrader market-data and account channels are implemented,
  disabled by default, and need Spotware approval, broker permission, demo credentials,
  symbol ids and `CTRADER_TRANSPORT_ENABLED=true` (see
  [docs/CTRADER.md](docs/CTRADER.md)). They run over Spotware's JSON WebSocket endpoint
  (`CTRADER_TRANSPORT_KIND=websocket`, `wss://<host>:5036`). A demo session has been
  verified end to end: application + account auth, `ProtoOATraderRes`, the asset list,
  and genuine EURUSD H1 trendbars. `ProtoOATrader` does not publish equity or margin, so
  the account panel shows those as **Unavailable**. `POST /api/ctrader/handshake`
  verifies the *orders* session read-only (auth, trader, broker symbol spec, reconcile,
  unrealized P&L), so readiness reflects an observed connection instead of a
  configuration guess. Execution still needs its own authorisation:
  `BROKER_ROUTING=ctrader_only`, the orders scope and the separate
  `CTRADER_AUTOTRADE_ENABLED` opt-in (legacy name:
  `CTRADER_DEMO_AUTOTRADE_ENABLED`), which is off — and for real money, the full
  AM-1 conjunction plus that account's recorded authorisation.
* One strategy is implemented; the registry makes adding strategies straightforward.
* MT5 execution defaults to a simulated terminal. A real account — demo **or**
  live since AM-2 — needs a Windows host with the official package, or the MQL5
  Expert Advisor bridge; a live one also needs `MT5_BRIDGE_ALLOW_LIVE=true` on
  that host. The cTrader execution socket needs its own orders-scope approval.
* Execution state is authoritative in `execution_records`. Realised daily P&L is
  measured from the broker's own balance across reconciliations
  (`app/execution/tracker.py`), so the daily loss limit does not depend on an
  external provider. The baseline is the balance at the day's first
  reconciliation, which means a bot started mid-day only counts what happened
  after it started; a submission is refused while no baseline exists. See
  [docs/EXECUTION.md](docs/EXECUTION.md#realised-pnl-and-the-daily-loss-limit).
* Authentication is an API key (`API_AUTH_ENABLED`/`API_KEY`), mandatory when
  `APP_ENV=staging|production`; there is no per-user identity yet. See
  [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md).
* Swap/overnight financing and slippage are not modelled in the paper or
  backtest ledger; margin is reported but not a trade precondition.
* Position sizing uses static conversion rates for KES accounts rather than live rates.
* Public holidays are reported as data gaps (weekends are excluded).

---

## 13. Security, operations and audits

| Document | Contents |
| --- | --- |
| [docs/PRODUCTION_READINESS_AUDIT.md](docs/PRODUCTION_READINESS_AUDIT.md) | findings register, verified capabilities, blockers, final classification |
| [docs/PRODUCTION_REMEDIATION_REPORT.md](docs/PRODUCTION_REMEDIATION_REPORT.md) | every fix, file list, migration, dependencies, test results, outstanding risks |
| [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md) | trust boundaries, authentication, the seven execution controls, fail-closed behaviour, known gaps |
| [docs/TRADING_RISK_POLICY.md](docs/TRADING_RISK_POLICY.md) | every money limit the code enforces, sizing maths, kill-switch semantics |
| [docs/BROKER_ADAPTER_STATUS.md](docs/BROKER_ADAPTER_STATUS.md) | per-broker capability matrix, what is simulated vs verified |
| [docs/MT5_BRIDGE.md](docs/MT5_BRIDGE.md) | the Windows MT5 bridge: install, security, state vocabulary, verification checklist |
| [docs/BACKTEST_VALIDATION.md](docs/BACKTEST_VALIDATION.md) | what the backtester guarantees, its limitations, and what would be required before any profitability claim |
| [docs/FRONTEND_SETTINGS_AUDIT.md](docs/FRONTEND_SETTINGS_AUDIT.md) | what was configurable before this upgrade, the gaps and the design decisions |
| [docs/FRONTEND_SETTINGS_IMPLEMENTATION.md](docs/FRONTEND_SETTINGS_IMPLEMENTATION.md) | settings service, API, migration, validation rules, tests, restart/reconnect matrix |
| [docs/SETTINGS_USER_GUIDE.md](docs/SETTINGS_USER_GUIDE.md) | how to operate every settings tab |
| [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md) | Ubuntu VPS, Docker Compose, TLS, firewall, backups, upgrades |
| [docs/OPERATIONS_RUNBOOK.md](docs/OPERATIONS_RUNBOOK.md) | daily checks, emergency stop, triage, restore, incidents |

Operational quick reference:

```bash
scripts/healthcheck.sh http://127.0.0.1:8000   # liveness, readiness, posture
scripts/backup_db.sh                            # backup before any migration
scripts/restore_db.sh --verify <backup>         # integrity check only
```

Deployment manifests: `Dockerfile`, `docker-compose.prod.yml`, `deploy/nginx.conf`.
Dependencies are pinned in `requirements.lock`; `requirements.txt` keeps human-readable ranges.

---

## 14. Disclaimer

MtaaGrid Auto is educational and research software. It does not provide financial advice,
does not guarantee profitability and must not be used to route real orders. Trading FX
carries substantial risk of loss.
