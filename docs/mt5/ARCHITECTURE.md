# MT5 connector — architecture

Status: **connector implemented and tested; no EGM terminal has been connected
yet.** Everything below describes code that exists in this repository. The one
thing the code cannot supply is a running MT5 terminal, and this page says so
wherever it matters.

---

## 1. Where MT5 sits

```
Ubuntu host
├── FastAPI backend (app/)                  ← this repository
│   ├── engines/            one supervisor, one engine per account
│   ├── risk/               sizing, exposure, trading day, policies
│   ├── execution/          ledger, idempotency, kill switch
│   └── broker/
│       ├── mt5_connection.py   ← connection manager (states, heartbeat)
│       ├── mt5_gateway.py      ← HTTP client for the terminal side
│       ├── mt5_account.py      ← per-account adapter (BrokerAdapter)
│       └── mt5.py              ← Simulated / Bridge / Python backends
├── MT5 integration surface (the gateway)
│   └── bridge/mt5_bridge/      ← FastAPI + official MetaTrader5 package
│       └── one worker process per broker account
└── Terminal
    └── MetaTrader 5 + the broker account (demo or live)
        (a Windows host, or Wine on this machine)
```

Two facts decide the shape:

1. **The official `MetaTrader5` Python package is Windows-only.** It talks to the
   terminal over Windows IPC; there is no Linux build and no Linux terminal.
2. **This backend never imports `MetaTrader5`.** It speaks HTTP to the gateway
   (`MT5GatewayClient`), so the terminal side can be a Windows VPS today and the
   same machine under Wine tomorrow without touching the trading engine.

The cTrader engine is completely separate: different adapter, different session,
different authorisation. An MT5 failure cannot stop cTrader, and the reverse is
also true.

---

## 2. Components and their responsibilities

| Component | File | Responsibility |
|---|---|---|
| Connection manager | `app/broker/mt5_connection.py` | The ten states, environment verification (demo **and** live), backoff, heartbeat, per-account links |
| Gateway client | `app/broker/mt5_gateway.py` | HTTP contract: sessions, account, symbols, quote, candles, positions, orders, history, reconcile, send/modify/close/cancel |
| Account adapter | `app/broker/mt5_account.py` | `BrokerAdapter` implementation used by engines and sessions |
| Backends | `app/broker/mt5.py` | `SimulatedMT5Backend` (tests), `MT5BridgeBackend` (gateway), `MT5PythonBackend` (Windows-only) |
| Gateway service | `bridge/mt5_bridge/` | FastAPI, bearer token, per-account terminal worker, `LiveAccountRefused` |
| API surface | `app/api/routes_mt5.py` | Status, sessions, account, symbols, market data, positions, pending, history, health |
| Verification | `scripts/verify_mt5_account.py` | Read-only operator evidence |

---

## 3. Connection states

`DEMO_VERIFIED` is deliberately **not** the same as `CONNECTED`. A socket that
answers proves nothing about whose money is behind it.

| State | Meaning |
|---|---|
| `DISCONNECTED` | No session. The default. |
| `CONNECTING` | A session is being opened. |
| `CONNECTED` | The gateway answers, but the account is not yet classified. Never used for reads. |
| `AUTHENTICATION_FAILED` | Wrong login/password, or the terminal rejected the session. |
| `BROKER_UNAVAILABLE` | The broker did not answer in time (timeout, 5xx, dropped socket). |
| `TERMINAL_UNAVAILABLE` | No terminal, or the terminal is not running on the gateway host. |
| `ACCOUNT_UNVERIFIED` | The account answered but **did not prove the environment the session declared**. |
| `DEMO_VERIFIED` | Explicit demo classification from the broker, matching a demo declaration. Permits reads. |
| `LIVE_VERIFIED` | Explicit real-account classification from the broker, matching a live declaration (AM-2). Permits reads. |
| `ERROR` | Anything unclassified. Treated as fatal until an operator looks. |

Transitions are recorded in a bounded per-account history
(`MT5Link.history`, last 20 entries) so the console can show *how* a link
reached its state, not only what it is.

---

## 4. Verification (fail closed)

`verify_demo_environment(payload)` in `mt5_connection.py` decides, and the rule
is one sentence long: **only an explicit demo classification passes.**

| Payload | Result | Why |
|---|---|---|
| `{"is_demo": true}` | verified | explicit |
| `{"environment": "demo"}` | verified | explicit |
| `{"is_demo": "true"}` | verified | parsed, not guessed |
| `{"is_demo": false}` | refused | live |
| `{"environment": "live"}` | refused | live |
| `{}` | **refused** | absent is not demo |
| `{"login": "52012345", ...}` | **refused** | the account number is never evidence |

That last row is the point: demo and live accounts share numbering at most
brokers, so a payload that merely *looks* like a demo account is refused.
`app/broker/mt5_account.py` uses the same helper, so the adapter and the manager
cannot disagree. Since AM-2 the mirror helper
(`verify_live_environment`) applies to a live declaration: an unstated
environment is refused in both directions, never assumed.

---

## 5. What a caller can and cannot do

Reads go through `MT5ConnectionManager.client_for(account_id)`, which refuses
unless the link is `DEMO_VERIFIED`. There is no path from a route to a terminal
that skips verification.

Execution has no HTTP surface at all — see [`SECURITY.md`](SECURITY.md) for why
`/api/mt5/orders` returns `403 EXECUTION_UNAVAILABLE` by design. Demo execution is
reached through a per-account engine with `execution_mode=demo`, which applies
the risk gate, the ledger's idempotency key, the kill switch and the audit trail.

---

## 6. Related

* [`UBUNTU_INSTALLATION.md`](UBUNTU_INSTALLATION.md) — Wine and the terminal.
* [`EGM_DEMO_SETUP.md`](EGM_DEMO_SETUP.md) — the account and the credentials.
* [`CONNECTION_TROUBLESHOOTING.md`](CONNECTION_TROUBLESHOOTING.md) — state by state.
* [`DEMO_EXECUTION_TESTING.md`](DEMO_EXECUTION_TESTING.md) — what is proven today.
* [`SECURITY.md`](SECURITY.md) — gates, secrets, bridge hardening.
