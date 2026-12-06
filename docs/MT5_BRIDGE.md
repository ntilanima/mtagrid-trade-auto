# MtaaGrid Auto — Windows MT5 bridge

The trading application runs on Ubuntu. The official `MetaTrader5` Python
package is **Windows-only** and drives an installed desktop terminal, so Ubuntu
cannot reach EGM Securities directly. The bridge closes that gap:

```
Ubuntu Forex AutoBot                    Windows host
┌──────────────────────┐   HTTPS +      ┌───────────────────────────┐
│ MT5Adapter           │   bearer       │ mt5_bridge (FastAPI)      │
│  └ MT5BridgeBackend  │───────────────▶│  └ MT5Terminal            │
│ ExecutionEngine      │   JSON         │      └ MetaTrader5 package│
│ Risk gate / ledger   │◀───────────────│          └ terminal64.exe │
└──────────────────────┘                │              └ EGM DEMO   │
                                        └───────────────────────────┘
```

The bridge is a **terminal adapter, not a strategy**. It has no risk engine, no
signal logic and no order ideas of its own: the Ubuntu side decides what to
trade; the bridge only refuses anything invalid, unsafe or not demo. That
separation is deliberate — the risk gate and the idempotency ledger stay in one
place.

---

## 1. What the bridge implements

`bridge/mt5_bridge/` is a self-contained service (it never imports `app.*`).

| Route | Purpose |
|---|---|
| `GET /livez` | process liveness only; the one unauthenticated route |
| `GET /health` | diagnostic state (see §4) |
| `POST /connect` | log the terminal in, verify demo, select symbols |
| `POST /disconnect` | release the terminal |
| `GET /account` | balance, equity, margin, free margin, leverage, currency, server |
| `GET /symbols` | contract metadata for the allowlist only |
| `GET /quote?symbol=EURUSD` | bid / ask / spread / time |
| `GET /positions` | open positions, allowlist-filtered |
| `GET /orders` | pending orders, allowlist-filtered |
| `GET /history?days=7` | closed deals with profit, commission and swap |
| `POST /order` | market **or** pending order with a mandatory stop |
| `GET /order/{client_order_id}` | result from the live session, then trade history |
| `POST /modify` | change stop and/or target |
| `POST /close` | full or partial close |
| `POST /cancel` | cancel a pending order |

These are exactly the paths `app/broker/mt5.py:MT5BridgeBackend` already calls,
so the Ubuntu application needed no protocol change to gain a real MT5 path.

### Validation performed before anything reaches the terminal

* symbol must be on `MT5_BRIDGE_SYMBOLS`, with `MT5_SYMBOL_SUFFIX` applied once
* volume must be finite, positive, above the broker minimum, at or below the
  bridge ceiling, and **exactly** on the broker's volume step — the bridge never
  rounds a size up past the requested risk
* a stop loss is mandatory; a take profit is optional
* stop and target must be on the correct side of the entry and outside
  `trade_stops_level` / `trade_freeze_level` × `point`
* a pending price must sit on the correct side of the market and outside the
  minimum distance
* the account must still match the environment the session declared — a demo
  session needs `trade_mode == 0`, a live session needs a real account (AM-2) —
  and the login must match the session's login, re-checked on every
  state-changing call, so a terminal switched to a different account (or a
  different kind of account) mid-session is refused

### "Acknowledged" is not "opened"

After a market deal the bridge reads the position back with
`positions_get(ticket=order)`. The response carries `position`,
`position_opened` and the raw `retcode`, so a caller can never mistake an
accepted request for a position that exists.

---

## 2. Security model

| Concern | Control |
|---|---|
| Caller identity | `Authorization: Bearer <MT5_BRIDGE_TOKEN>`, compared with `hmac.compare_digest` |
| Unconfigured bridge | an empty or short token fails at start-up **and** denies every request |
| Live accounts | refused with `403 LIVE_ACCOUNT_REFUSED`; no setting disables this |
| Exposure | binds `127.0.0.1` by default; TLS via `MT5_BRIDGE_TLS_CERTFILE` / `_KEYFILE` |
| Secrets | the password only reaches `mt5.initialize()`; responses and logs never carry it or the token |
| Schema disclosure | FastAPI docs, redoc and openapi are disabled |
| Ambiguous outcomes | `order_send` returning nothing becomes `502 ORDER_OUTCOME_UNKNOWN`, never a fabricated fill |

The bridge logs the event, symbol, side, volume and `retcode` — never an order
body, an idempotency key or a credential.

**Never expose the bridge port to the internet.** If the Ubuntu host and the
Windows terminal are on different networks, put the bridge behind a VPN or a TLS
reverse proxy; the bearer token is a shared secret, not a substitute for network
isolation.
---

## 3. Install on the Windows host

1. **Install the terminal.** Install MetaTrader 5, then log into the EGM
   Securities **DEMO** account once so it downloads history and can populate
   Market Watch.
2. **Install Python 3.11 or 3.12** (64-bit) on the same machine.
3. **Install the bridge dependencies:**
   ```bat
   cd C:\mtagrid\forex-autobot
   py -3.12 -m venv .venv-bridge
   .venv-bridge\Scripts\pip install -r bridge\requirements.txt
   ```
4. **Create `bridge\.env.bridge`** from the example and fill it in:
   ```bat
   copy bridge\.env.bridge.example bridge\.env.bridge
   notepad bridge\.env.bridge
   ```
   Generate the token once and use the **same value** on the Ubuntu side:
   ```bat
   .venv-bridge\Scripts\python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
   Required: `MT5_BRIDGE_TOKEN`, `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER`.
   Set `MT5_SYMBOL_SUFFIX` if EGM appends one (for example `.r`).
5. **Start it** with the terminal open and logged in:
   ```bat
   cd C:\mtagrid\forex-autobot
   .venv-bridge\Scripts\python -m bridge.mt5_bridge
   ```
6. **Verify from Windows:**
   ```bat
   curl -H "Authorization: Bearer <token>" http://127.0.0.1:8765/livez
   curl -H "Authorization: Bearer <token>" http://127.0.0.1:8765/health
   curl -X POST -H "Authorization: Bearer <token>" http://127.0.0.1:8765/connect
   ```
   `state` becomes `connected` after a successful `POST /connect`.

### Hosting the bridge in the cloud

`deploy/cloud-bridge/` is the runbook for running this same gateway on a cloud
Windows instance (no third party holds the MT5 password): instance and network
rules, the terminal's interactive-session requirement, TLS in front, the
`python -m bridge.mt5_bridge.provision` tool that generates the token and the
two-key live switch, and `scripts/verify_mt5_gateway.py` for proving the path
from the Ubuntu host. A Linux/Wine container is deliberately **not** offered —
see that README's first section for why.

The endpoint can also be changed from the console (`Settings → MT5 transport`,
admin only): it writes this `MT5_BRIDGE_URL`/`MT5_BRIDGE_TOKEN` pair to the
deployment's env file with a backup and answers `restart_required` — see
`docs/LIVE_TRANSPORT.md` §C.

A third option — a provider-hosted terminal (MetaApi-class) reached through a new
adapter — is **scoped and partly built**: `docs/MT5_PROVIDER_PLAN.md` has the
contract, requirements and decisions; `bridge/mt5_provider/` is the implemented
provider **bridge** (same HTTP contract, so this app is unchanged) with a
deterministic simulator and a sealed `ProviderClient` seam. A real vendor client is
the outstanding phase, and `docs/MT5_PROVIDER.md` says exactly what it must do.

### Run it as a service

Use [NSSM](https://nssm.cc/) so the bridge survives a reboot:

```bat
nssm install MT5Bridge "C:\mtagrid\forex-autobot\.venv-bridge\Scripts\python.exe" "-m bridge.mt5_bridge"
nssm set MT5Bridge AppDirectory "C:\mtagrid\forex-autobot"
nssm set MT5Bridge Start SERVICE_AUTO_START
nssm start MT5Bridge
```

The terminal must also auto-start and auto-login to the demo account. The bridge
can call `initialize()` with credentials, but a terminal that has never run has
no history and no symbols.

---

## 4. State vocabulary

`GET /health` (and `GET /api/autotrader/brokers/health` on the Ubuntu side)
returns one `state`, so the console can tell these apart instead of showing a
single "disconnected":

| `state` | Meaning | Trading possible |
|---|---|---|
| `connected` | terminal logged in, environment verified against the declaration, bridge initialised | yes |
| `authenticated` | terminal logged in and environment verified, `/connect` not called yet | no |
| `not_authenticated` | terminal running, no account logged in | no |
| `terminal_unavailable` | `MetaTrader5` package or the terminal itself is missing | no |
| `bridge_unreachable` | the Ubuntu host cannot reach the bridge | no |
| `live_account_refused` | the terminal is on a **live** account but this session/host declared demo (or the host forbids live) | no |
| `account_mismatch` | the terminal is on a different login than requested, or on a demo account for a live declaration | no |
| `simulated` | `MT5_SIMULATED=true`; no terminal is contacted | n/a |
| `disconnected` | an adapter exists but this process is not connected | no |

---

## 5. Ubuntu-side configuration

In the application's `.env`:

```env
# The terminal is reachable through the bridge, not through this host.
MT5_SIMULATED=false
MT5_BRIDGE_URL=https://mt5-bridge.internal:8765
MT5_BRIDGE_TOKEN=<the same token as bridge/.env.bridge>
MT5_SYMBOL_SUFFIX=
# Execution still needs the layer and a routing that includes MT5.
EXECUTION_LAYER_ENABLED=true
EXECUTION_ENVIRONMENT=demo
BROKER_ROUTING=mt5_only        # or hybrid, with HYBRID_DUAL_EXECUTION=false
```

With `MT5_SIMULATED=false` and no bridge URL the adapter falls back to the
native `MetaTrader5` package, which cannot import on Ubuntu — the adapter then
reports `state: terminal_unavailable` instead of pretending to be connected.

Diagnostics: `GET /api/autotrader/brokers/health` returns both brokers with
`state`, `healthy`, `connected`, `bridge_reachable` and the demo verification.

---

## 6. Verification status — read this before claiming MT5 works

| Step | Status |
|---|---|
| Bridge service implemented, unit + integration tested against a fake terminal | **verified** (65 tests) |
| Ubuntu `MT5BridgeBackend` protocol compatibility | **tested** against the same fake terminal |
| Adapter health vocabulary end to end | **verified** via `/api/autotrader/brokers/health` |
| Real Windows terminal installed and logged in | **not done** — no Windows host on this workstation |
| Real EGM demo login through the bridge | **not verified** |
| Real MT5 demo order → position → SL/TP → close | **not verified** |

Nothing here should be reported as a live MT5 demo execution. The blocker is
external (a Windows host running the terminal), not code. Once the bridge is
reachable, the checklist is:

1. `GET /health` → `state: connected`, `is_demo: true`
2. `GET /account` → the real EGM balance, currency and server
3. `GET /quote?symbol=EURUSD` → a live bid/ask
4. `POST /order` with the minimum valid volume and a stop → `retcode: 10009`,
   `position_opened: true`
5. `GET /positions` → the position with its stop and target
6. `POST /close` → `retcode: 10009`, position gone
7. Ubuntu: `POST /api/autotrader/connect`, then `POST /api/autotrader/reconcile`
   → the broker's position set matches the ledger

---

## 7. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `401 UNAUTHORIZED` | missing/wrong token, or an empty token in the bridge env | copy the exact token to both hosts |
| `403 LIVE_ACCOUNT_REFUSED` | terminal logged into a real account | log the terminal into the EGM DEMO account |
| `409 ACCOUNT_MISMATCH` | terminal logged into a different login | align `MT5_LOGIN` with the terminal |
| `409 TERMINAL_NOT_AUTHENTICATED` | terminal closed or logged out | start the terminal, log in, `POST /connect` |
| `503 TERMINAL_UNAVAILABLE` | package missing or terminal path wrong | install it; set `MT5_TERMINAL_PATH` |
| `422 SYMBOL_NOT_ALLOWED` | symbol missing from the allowlist or wrong suffix | fix `MT5_BRIDGE_SYMBOLS` / `MT5_SYMBOL_SUFFIX` |
| `422 INVALID_ORDER` "minimum distance" | stop too close to the market | widen it past `trade_stops_level × point` |
| `422 INVALID_ORDER` "never rounds" | volume off the broker step | size to `volume_step` |
| `502 ORDER_OUTCOME_UNKNOWN` | the terminal did not answer `order_send` | reconcile positions before retrying |

---

## 8. Known limitations

* **Server time, not UTC.** MT5 stamps positions and deals in the broker's
  server timezone; the bridge forwards the raw epoch value, which the Ubuntu
  adapter displays as UTC, so a UTC+2 server reads two hours ahead. Display
  only — nothing in the risk gate depends on it.
* **Comment truncation.** MT5 stores at most 31 characters of `comment`. The
  bridge keeps the full idempotency key in the live session and falls back to a
  31-character history match after a restart; the Ubuntu ledger remains the
  durable source of truth.
* **Position identity in netting accounts.** A netting account merges positions,
  so `positions_get(ticket=order)` can be empty while a position exists under a
  different ticket. The bridge then reports `position_opened: false` instead of
  guessing, and reconciliation resolves it.
* **One order at a time.** The `MetaTrader5` package is not thread safe, so
  every call is serialised behind one lock. That suits this system's order rate;
  it is not built for high-frequency use.
* **No candle endpoint.** Historical bars belong to the market-data layer
  (`app/market_data`), which owns provenance and quality. A second, unvalidated
  price path through the execution adapter was deliberately avoided.


---

## Multi-account gateway (M3)

Since M3 the bridge is a **gateway**: one HTTP service supervising one child
process per trading account. Each child owns its own terminal session, because
the official `MetaTrader5` package keeps a single global terminal connection per
process.

```
Ubuntu (MtaaGrid Auto)                        Windows host
accounts + encrypted credentials              gateway (this service)
        |                                          |-- worker: account A -> terminal A
        |  HTTPS + bearer token                    |-- worker: account B -> terminal B
        +----------------------------------------->|-- worker: account C -> terminal C
```

### API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/accounts` | sessions, states, cap |
| POST | `/accounts/{account_id}` | start a session (login, password, server, symbols) |
| DELETE | `/accounts/{account_id}` | stop it |
| GET | `/accounts/{id}/status` `/account` `/symbols` `/quote` `/candles` | terminal reads |
| GET | `/accounts/{id}/positions` `/orders` `/history` | book and history |
| POST | `/accounts/{id}/order` `/modify` `/close` `/cancel` | execution, re-verified as demo |
| POST | `/accounts/{id}/reconcile` | account + positions + orders in one answer |

The legacy single-account routes (`/connect`, `/account`, ...) still exist for
the one terminal configured in `.env.bridge`; a gateway with no default account
simply refuses them.

### Install as a Windows service

```bat
py -3.12 -m venv .venv-bridge
.venv-bridge\Scripts\pip install -r bridge\requirements.txt
.venv-bridge\Scripts\pip install pywin32
copy bridge\.env.bridge.example bridge\.env.bridge   &&  notepad bridge\.env.bridge

REM first run in the foreground to see the log
.venv-bridge\Scripts\python -m mt5_bridge.service --foreground

REM then install it
.venv-bridge\Scripts\python -m mt5_bridge.service install
.venv-bridge\Scripts\python -m mt5_bridge.service start
```

Without `pywin32` the module still imports; `--foreground` remains available and
the installer prints what is missing instead of pretending to install.

### EGM Securities

EGM Securities is an ordinary MT5 broker here: set the account's `server` to its
server name (for example `EGM Securities-Demo`) and, when the broker suffixes its
symbols, `MT5_SYMBOL_SUFFIX` (for example `.r`). The gateway strips the suffix
when it reports symbols to the application, and keeps the broker's own spelling
when it talks to the terminal.

`MT5_BRIDGE_ALLOWED_SERVERS=EGM Securities-Demo` pins the gateway to that broker.

### Policy knobs

```env
MT5_BRIDGE_MAX_SESSIONS=4          # processes this gateway may run
MT5_BRIDGE_IDLE_TTL_SECONDS=900    # an unused session is stopped
MT5_BRIDGE_ALLOWED_SERVERS=        # empty = accept any server the operator sets
MT5_BRIDGE_TERMINAL_ROOT=          # optional: terminal paths must live here
```

### Diagnosing a missing gateway

`GET /api/mt5/status` reports `gateway_configured` and a `blocking` list naming the
exact settings this deployment is missing, in the order an operator would fix them
(`MT5_ENABLED`, `MT5_BRIDGE_URL`, `MT5_BRIDGE_TOKEN`). Once both are set it returns
a `gateway_probe` hint instead of claiming reachability — the route performs no
network I/O, so "configured" is never reported as "reachable" — and
`live_windows_requirements` for the two things only the Windows host can set
(`MT5_BRIDGE_ALLOW_LIVE`, and the live server in `MT5_BRIDGE_ALLOWED_SERVERS`). An
engine start or a console session with no gateway raises
`MT5_GATEWAY_NOT_CONFIGURED` — the same code account verification uses — instead of
a bare connection error, so the console and the runbook name the same gap.

### What the gateway refuses, and why

* **Live accounts** — at request validation, on the Linux side, and again by the
  terminal before every trade.
* **A login change on a running session** — `SESSION_CONFLICT`; stop it and start
  a new one.
* **A server or symbol outside the allow-list** — before a process exists.
* **A terminal path outside `MT5_BRIDGE_TERMINAL_ROOT`** — a request cannot point
  the gateway at an arbitrary executable.
* **A second session beyond the cap** — `TOO_MANY_SESSIONS`.

A worker that crashes or hangs is marked `ERROR` and stopped. It is never
replaced by a session for another account; the next request must start it again
for the same identity.
