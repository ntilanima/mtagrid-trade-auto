# MtaaGrid Auto — operator console (React + Vite)

A React 19 console for the FastAPI backend in this repository. When built, it is
served at **`/app`** and **`/` redirects to it** (`/console` is an alias). The
original single-file dashboard is always available at **`/dashboard`**, and `/`
falls back to it when no bundle exists.

## Safety rules this frontend obeys

1. **The browser enforces nothing.** Every restriction (live trading lock, kill
   switch, rate limits, authentication, risk gate) is enforced server-side. The
   console *reports* the server's verdict and never assumes it.
2. **No broker credential is ever collected.** There is no broker login form, no
   broker token field and no broker password input; broker secrets are written
   through the account registry's write-only credential form, which sends them
   once to be encrypted and never returns a value. The one password the console
   can ask for is a **platform user's own**, and only when the server reports
   that `AUTH_USERS_ENABLED` makes a login usable (`src/components/LoginDialog.jsx`,
   `docs/AUTH.md`). It is a password for a person, never for a broker account.
3. **It fails closed.** If `/api/status` cannot be read, the safety strip says
   so and tells the operator to treat the deployment as halted.
4. **Simulated data is labelled.** Anything the backend does not serve is marked
   `SAMPLE` / `NOT IMPLEMENTED` instead of being presented as market data.
5. **The API key lives in `sessionStorage`**, is sent only to the same origin in
   `X-API-Key`, and is never written into the DOM or a log. A user token follows
   the same rule and is sent as `Authorization: Bearer`.
6. **A capability is described from the server's answer, not from memory.** The
   live-trading copy reads `/api/status.live_trading` (`permitted`,
   `authorised`, `blocking_reasons`); `tests/test_console_live_copy.py` fails if a
   page restates "live is impossible", which was true before AM-1/AM-2 and is
   false now.

## Develop

```bash
cd frontend
npm ci
npm run dev            # http://127.0.0.1:5173/app/ , proxies /api to :8000
```

Run the API separately:

```bash
.venv/bin/uvicorn app.main:app --port 8000
```

Vite proxies `/api`, `/health`, `/ready`, `/metrics` and `/livez` to
`127.0.0.1:8000`, so the console always talks to the real backend.

## Build

```bash
cd frontend
npm ci
npm run build          # writes frontend/dist
```

Then restart the API: `create_app()` mounts `frontend/dist` at `/app` when
`index.html` exists, and `/` then redirects there. Without a build, `/` serves
the legacy dashboard and `/app` returns a short page explaining the command —
never a stack trace.

`frontend/dist` and `frontend/node_modules` are git-ignored; the Docker image
builds the bundle in a Node stage (see the root `Dockerfile`).

## Check that it renders — not just that it builds

```bash
npm run smoke -- --url http://127.0.0.1:8020/app/ --routes overview,risk
```

`vite build` validates the module graph and nothing else. It cannot see a temporal
dead zone, a hook reading a `const` declared below it, or a component that throws on
first render — each of which produces a **successful build and a blank page**. The
smoke script loads the built bundle in headless Chrome over the DevTools protocol
(no npm packages), waits for React to mount, and fails on any uncaught exception,
`console.error` or 4xx/5xx response.

It has already earned its place: a drawer accessibility change put a `useEffect`
above the `useState`/`useRef` it read, which built cleanly and threw
`ReferenceError: Cannot access 'f' before initialization` on every route.

A **tab** is component state, not a URL, so the smoke script cannot reach one. Use
the tab probe for that — it opens Settings and clicks every tab, reporting the text
on screen and any thrown exception:

```bash
node scripts/tabs.mjs --url http://127.0.0.1:8020/app/
```

That check exists because it caught a real one: `AccountsPanel` rendered a card
whose values were declared in another panel's scope, so the first click on
*Account management* threw `ReferenceError` and React unmounted the whole console —
every tab after it looked blank.

`tests/test_console_smoke.py` runs the same check as part of the Python suite,
serving the bundle itself, and skips with the reason when node, a Chrome binary or
a build is absent.

## What each page reads

| Page | Source |
|---|---|
| Command Centre | `/api/command-centre` — one durable snapshot; read-only, opens no broker session |
| Engine fleet | `GET /api/engines` (supervisor view) + `POST /api/engines/bulk` for one action over many engines, plus the per-engine start/pause/resume/restart/reconcile/stop and `POST /api/engines/emergency-stop`; no order-shaped call exists |
| Overview | `/api/status`, `/api/paper/account`, `/api/paper/positions`, `/api/paper/trades`, `/api/paper/performance`, `/api/signals` |
| Market intelligence | `/api/analysis/indicators`, `/api/ai/explain` |
| Live market | `/api/meta` + `/api/candles` (last stored close per symbol, labelled indicative) |
| Signals | `/api/signals`, `POST /api/analysis/scan` |
| Strategy centre | `/api/meta`, `/api/backtests` (parameter snapshot) + documented concepts |
| Automated trading | `/api/autotrader` and its control routes; the **Cycle** button posts `/api/autotrader/cycle` and is only enabled when the backend advertises `controls.cycle` (`CTRADER_DEMO_AUTOTRADE_ENABLED`) |
| Execution centre | `GET /api/autotrader/executions` — the append-only lifecycle log (signal → risk → authorisation → submission → acknowledgement → position → modification → closure → reconciliation); read-only, no order controls |
| Trade history | `GET /api/autotrader/trade-history?days=7` — realised deals the brokers reported (profit, commission, swap, fee), read-only; `include_raw=1` adds the broker's own message |
| Trade terminal | `/api/paper/*`, `/api/autotrader` positions/pending/history |
| Broker connections | `/api/autotrader`, `/api/market-data/health`, `/api/ctrader` (account sync, verify and the read-only orders-session handshake are explicit POSTs) |
| Accounts | `/api/paper/account`, `/api/paper/positions`, `/api/autotrader` accounts/positions/history, `/api/ctrader/account`, `/api/market-data/health`, `GET /api/engines`, `/api/accounts`, with a display-only account switcher (the live tab states the deployment's posture from `/api/status.live_trading`) |
| Risk management | `/api/status` (`risk_policy`), `/api/autotrader` risk readouts |
| Backtesting | `POST /api/backtests`, `GET /api/backtests[/{id}]` |
| Portfolio analytics | `/api/reports/performance`, `/api/paper/performance` |
| Economic calendar | **static sample placeholders** (no backend provider) |
| Notifications | `/api/status` (`notifications`) + a local-only inbox |
| Activity & audit | `/api/metrics` counters + this browser session |
| Settings | `/api/status`, `/api/market-data/quality`, `POST /api/market-data/sync`, local preferences |

### cTrader demo account

**Broker connections** shows the read-only cTrader account: broker, masked
account, DEMO, connection state, balance, currency, equity/used/free margin,
leverage and the last sync. **Sync account** calls
`POST /api/ctrader/account/sync`; **Verify market data** calls
`POST /api/ctrader/verify` and reports the genuine candle source and last
timestamp. The GET never opens a socket, and no credential or full account id is
ever rendered. Equity and margin show **Unavailable** because `ProtoOATrader`
does not publish them; the balance is never substituted. **Accounts** lists the
verified demo account as its own isolated ledger.

### Account switching

The Accounts page keeps the prototype's account switcher: the paper sandbox,
every connected broker account and the locked live account are listed as chips.
The choice is stored in `localStorage` under `mtaagrid_account_focus` and only
changes **which isolated ledger is rendered**. It cannot route an order, move
money or make one account fall back to another; every panel is built from that
account's own API payload (`/api/paper/*` for paper, `/api/autotrader`
accounts/positions/history for a broker). A configured but disconnected adapter
is shown disabled, because no account payload exists to display.

## Layout

```
src/
  App.jsx                 shell: navigation, status polling, API-key prompt
  components/             ui primitives, safety strip, candlestick + recharts wrappers
  pages/                  one file per workspace (16)
  lib/api.js              single fetch wrapper (key, errors, 401 -> AuthRequiredError)
  lib/hooks.js            useApi / useLocalState
  lib/sessionLog.js       browser-session activity log
```

## Verified

* Build: `npm run build` (Vite 6, 2216 modules).
* All 16 pages render in headless Chrome with **zero console errors** (a scripted
  click-through was used during development).
* With `API_AUTH_ENABLED=true`: the shell loads, `/api/*` returns 401, the key
  prompt appears, applying the key loads real data, and the key never appears in
  the DOM.
* `tests/test_console.py` asserts the deployment contract on every Python test
  run.
