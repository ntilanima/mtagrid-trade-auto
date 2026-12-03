# MtaaGrid Auto — operator console (React + Vite)

A React 19 console for the FastAPI backend in this repository. When built, it is
served at **`/app`** and **`/` redirects to it** (`/console` is an alias). The
original single-file dashboard is always available at **`/dashboard`**, and `/`
falls back to it when no bundle exists.

## Safety rules this frontend obeys

1. **The browser enforces nothing.** Every restriction (live trading lock, kill
   switch, rate limits, authentication, risk gate) is enforced server-side. The
   console *reports* the server's verdict and never assumes it.
2. **No credential is ever collected.** There is no broker login form, no token
   field, no password input. Broker credentials live in the server environment.
3. **It fails closed.** If `/api/status` cannot be read, the safety strip says
   so and tells the operator to treat the deployment as halted.
4. **Simulated data is labelled.** Anything the backend does not serve is marked
   `SAMPLE` / `NOT IMPLEMENTED` instead of being presented as market data.
5. **The API key lives in `sessionStorage`**, is sent only to the same origin in
   `X-API-Key`, and is never written into the DOM or a log.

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

## What each page reads

| Page | Source |
|---|---|
| Overview | `/api/status`, `/api/paper/account`, `/api/paper/positions`, `/api/paper/trades`, `/api/paper/performance`, `/api/signals` |
| Market intelligence | `/api/analysis/indicators`, `/api/ai/explain` |
| Live market | `/api/meta` + `/api/candles` (last stored close per symbol, labelled indicative) |
| Signals | `/api/signals`, `POST /api/analysis/scan` |
| Strategy centre | `/api/meta`, `/api/backtests` (parameter snapshot) + documented concepts |
| Automated trading | `/api/autotrader` and its control routes |
| Trade terminal | `/api/paper/*`, `/api/autotrader` positions/pending/history |
| Broker connections | `/api/autotrader`, `/api/market-data/health` |
| Accounts | `/api/paper/account`, `/api/autotrader` accounts |
| Risk management | `/api/status` (`risk_policy`), `/api/autotrader` risk readouts |
| Backtesting | `POST /api/backtests`, `GET /api/backtests[/{id}]` |
| Portfolio analytics | `/api/reports/performance`, `/api/paper/performance` |
| Economic calendar | **static sample placeholders** (no backend provider) |
| Notifications | `/api/status` (`notifications`) + a local-only inbox |
| Activity & audit | `/api/metrics` counters + this browser session |
| Settings | `/api/status`, `/api/market-data/quality`, `POST /api/market-data/sync`, local preferences |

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
