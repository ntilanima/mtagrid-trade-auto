# API documentation — MtaaGrid Auto

Verified against the running application on 2026-12-04: **114 paths / 129
operations**. This page describes what exists; `/docs` (Swagger) is authoritative
when enabled, and it is disabled in production (`EXPOSE_DOCS=false`).

| Group | Paths | What it is for |
|---|---|---|
| `accounts` | 21 | Registry, credentials, verification, live authorisation, per-account snapshot/symbols/candles/positions/deals |
| `autotrader` | 14 | Legacy single-execution engine: connect, cycle, protect, reconcile, halt, release |
| `ctrader` | 11 | Read-only cTrader feed and account session |
| `mt5` | 11 | Connector status, sessions, account, symbols, market data, positions, pending, history, health |
| `engines` | 10 | Per-account engines: start/pause/resume/stop/restart/reconcile/emergency-stop |
| `settings` | 8 | Read/update/reset/audit, broker test, notification test |
| `config` | 7 | Scoped configuration registry: sections, effective, preview, revisions, rollback |
| `paper` | 6 | Paper account, positions, trades, performance, tick, reset |
| `backtests` | 4 | Create, list, detail, performance report |
| `command-centre` | 2 | One durable snapshot + activity feed |
| `notifications` | 2 | Status and a render-only preview (never sends) |
| `broker-connections` | 2 | Connection records used by the registry |
| `deployment` | 2 | Readiness report and build info |
| `market-data` / `analysis` / `reports` | 7 | Health, quality, sync, scan, explain, performance |
| `system` | 4 | `/health`, `/livez`, `/ready`, `/metrics` |

---

## Conventions

**Authentication.** One API key, sent as `X-API-Key: <key>` (or
`Authorization: Bearer <key>`). `API_AUTH_ENABLED=true` is mandatory in
staging/production — `scripts/preflight.py` fails without it. Rotation is
supported: `API_KEY_PREVIOUS` stays valid until removed.

**Public paths** (no key): `/`, `/dashboard`, `/console`, `/health`, `/healthz`,
`/livez`, `/ready`, `/favicon.ico`.

**Responses.** JSON. Errors are `{"detail": <string|object>, "code": "<STABLE_CODE>"}`.
Branch on `code`; `detail` is for humans.

**Every response** carries `X-MtaaGrid-Mode: paper` and `X-Execution: disabled`.

**Rate limits.** `RATE_LIMIT_REQUESTS` per `RATE_LIMIT_WINDOW_SECONDS` per client
(default 240/60 s), 429 with `Retry-After`. Bodies capped at
`MAX_REQUEST_BYTES` (1 MiB).

**Correlation.** Send `X-Request-ID` to have it echoed and attached to every log
line for that request; one is generated and returned if you do not.

---

## Paths that do not exist, on purpose

Any request whose path contains `order(s)`, `execute`, `execution`, `live`,
`funding`, `withdraw`, `deposit` or `transfer` is refused **before routing**:

```
GET /api/mt5/orders
403 {"detail": "Order execution, live trading and funding are not available. …",
     "code": "EXECUTION_UNAVAILABLE", "live_trading_enabled": false}
```

That is `app/safety.py` plus `app/api/middleware.py`, and `tests/test_api.py`

---

## Examples

**Posture**

```bash
curl -s -H "X-API-Key: $KEY" localhost:8000/api/status
curl -s -H "X-API-Key: $KEY" localhost:8000/api/deployment/readiness
```

**Accounts and their broker facts**

```bash
curl -s -H "X-API-Key: $KEY" localhost:8000/api/accounts
curl -s -H "X-API-Key: $KEY" localhost:8000/api/accounts/<uuid>/snapshot
curl -s -H "X-API-Key: $KEY" "localhost:8000/api/accounts/<uuid>/symbols?symbols=EURUSD"
```

**Engines**

```bash
curl -s -H "X-API-Key: $KEY" localhost:8000/api/engines
curl -s -X POST -H "X-API-Key: $KEY" localhost:8000/api/engines/<id>/start
curl -s -X POST -H "X-API-Key: $KEY" -H 'content-type: application/json' \
     -d '{"reason":"operator"}' localhost:8000/api/engines/<id>/stop
curl -s -X POST -H "X-API-Key: $KEY" -H 'content-type: application/json' \
     -d '{"reason":"operator"}' localhost:8000/api/engines/emergency-stop
```

**MT5 (read-only; no order route exists)**

```bash
curl -s -H "X-API-Key: $KEY" localhost:8000/api/mt5/status
curl -s -X POST -H "X-API-Key: $KEY" -H 'content-type: application/json' \
     -d '{"account_id":"<uuid>"}' localhost:8000/api/mt5/sessions   # 403 unless MT5_ENABLED=true
curl -s -H "X-API-Key: $KEY" localhost:8000/api/mt5/accounts/<uuid>/account
curl -s -H "X-API-Key: $KEY" \
     "localhost:8000/api/mt5/accounts/<uuid>/market-data/EURUSD?timeframe=H1&count=50"
```

**Configuration, with preview and rollback**

```bash
curl -s -X POST -H "X-API-Key: $KEY" -H 'content-type: application/json' \
     -d '{"risk_per_trade_pct":0.25}' \
     localhost:8000/api/config/account/<uuid>/risk/preview
curl -s -X PUT -H "X-API-Key: $KEY" -H 'content-type: application/json' \
     -d '{"risk_per_trade_pct":0.25}' localhost:8000/api/config/account/<uuid>/risk
curl -s -H "X-API-Key: $KEY" localhost:8000/api/config/account/<uuid>/risk/revisions
curl -s -X POST -H "X-API-Key: $KEY" \
     localhost:8000/api/config/account/<uuid>/risk/rollback/<revision-id>
```

---

## Status codes you will actually see

| Code | Meaning here |
|---|---|
| 200 | Fine |
| 400 | Validation failure (`code` names the field) |
| 401 | Missing or incorrect API key |
| 403 | `EXECUTION_UNAVAILABLE`, `LIVE_ACCOUNT_LOCKED`, `MT5_ENVIRONMENT_REFUSED` |
| 404 | Unknown account or engine |
| 409 | Not an MT5 account, credentials incomplete, engine already running |
| 429 | Rate limited |
| 503 | Broker or gateway unavailable — safe to retry only for reads |

---

## Client guidance for the Android app

* Authenticate with a per-device token, not the deployment key. Until the auth
  milestone lands, a mobile build must ship **no** key: cached read-only views
  only.
* Treat 403 `EXECUTION_UNAVAILABLE` as permanent, never as a retryable error.
* Poll `/api/command-centre` (5 s) and `/api/engines` (5 s); there is no
  WebSocket endpoint in this build.
* Never store broker credentials on the device: the backend keeps them encrypted
  and no endpoint returns a value.

asserts it. Order submission happens only inside the engine path, never over HTTP.
