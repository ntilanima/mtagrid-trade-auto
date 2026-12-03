# cTrader integration (read-only)

Two independent approvals are required before any real data can flow:

1. **Spotware / cTrader Open API application approval** — an application id, secret and
   OAuth permission for the `trendbars` scope.
2. **Broker permission** — the broker must allow external automated software and the
   specific read-only integration for the account in question.

Neither approval implies the other. Until both exist, keep
`MARKET_DATA_PROVIDER=synthetic` (default) or let the cTrader path fall back to the mock
feed.

## Current state

* `CTraderMockProvider` (`ctrader-mock`) generates deterministic candles labelled as
  simulated, with `is_synthetic = true`. It is used automatically when
  `MARKET_DATA_PROVIDER=ctrader` but approval or credentials are missing.
* `CTraderReadOnlyProvider` validates approval, credentials and the demo flag, exposes
  `health()` with token-expiry information, and fetches historical trendbars through
  the configured transport (`CTraderWebSocketTransport` by default) when explicitly
  enabled.
* `CTraderJSONTransport` speaks the documented Open API wire format: a TLS
  connection to `CTRADER_HOST:CTRADER_PORT`, 4-byte big-endian length prefixes, JSON frames such as
  `{"clientMsgId": "...", "payloadType": 2137, "payload": {...}}`.
  The request sequence is application auth (2100) → demo account auth (2102) →
  `ProtoOAGetTrendbarsReq` (2137).
* `CTraderWebSocketTransport` (`CTRADER_TRANSPORT_KIND=websocket`, the default)
  speaks the **JSON WebSocket** flavour that Spotware actually serves:
  `wss://CTRADER_HOST:CTRADER_WS_PORT` (5036), the same JSON frames without the
  length prefix, and the same auth → account-auth → trendbars sequence. It keeps
  the same payload allow-list, rate limiter, retry/backoff policy and error
  mapping, and it is what the verified demo session below used.
* The `socket` transport remains for protobuf-framed deployments and for tests
  that inject a scripted socket. JSON sent to port 5035 is not a protobuf
  message, so the proxy closes the connection: use `websocket` against
  Spotware's demo/live proxy.
* The transport can only send the three payload types in
  `app.broker.ctrader_protocol.ALLOWED_REQUEST_TYPES`. Order, position and funding
  payload types are absent, and both `encode_request` (socket path) and
  `encode_websocket_request` (WebSocket path) refuse anything else, so no order can be
  produced even by a coding mistake elsewhere.
* There is no order path in this transport and none will be added to it.
  Execution lives in the separate orders-scope session
  (`app/broker/ctrader_execution_transport.py`), which has its own approval,
  its own payload allow-list and its own failure policy; see
  [EXECUTION.md](EXECUTION.md).

### Enabling it

Real candles need a third, independent opt-in: `CTRADER_TRANSPORT_ENABLED=true`. It is a
network switch for read-only market data, **not** an execution switch. When it is false,
`fetch_candles` raises `CTraderTransportUnavailable` and the dashboard keeps showing the
simulated/mock data it already has.

## Configuration

```env
MARKET_DATA_PROVIDER=ctrader
CTRADER_API_APPROVED=false        # true only after written approval
# Separate orders-scope approval for broker execution. Off by default; the
# session is simulated unless CTRADER_EXECUTION_SIMULATED is turned off.
CTRADER_EXECUTION_ENABLED=false
CTRADER_EXECUTION_SIMULATED=true
CTRADER_IS_DEMO=true              # live accounts are rejected
CTRADER_CLIENT_ID=
CTRADER_CLIENT_SECRET=
CTRADER_ACCESS_TOKEN=
CTRADER_REFRESH_TOKEN=
CTRADER_ACCOUNT_ID=               # numeric demo ctidTraderAccountId
CTRADER_HOST=demo.ctraderapi.com
CTRADER_PORT=5035

# Wire format. websocket = JSON over wss://<host>:5036 (Spotware's JSON endpoint);
# socket = length-prefixed Protobuf framing on CTRADER_PORT, for tests/protobuf hosts.
CTRADER_TRANSPORT_KIND=websocket
CTRADER_WS_PORT=5036

# Read-only trendbar transport
CTRADER_TRANSPORT_ENABLED=false
CTRADER_SYMBOL_IDS=EURUSD=1,GBPUSD=2
CTRADER_RATE_LIMIT_PER_SECOND=5
CTRADER_TIMEOUT_SECONDS=15
CTRADER_MAX_RETRIES=2
```

`CTRADER_SYMBOL_IDS` maps application symbols to broker symbol ids (available from your
broker's symbol list). A missing mapping fails loudly — the adapter never guesses.

Secrets belong in the environment or a secret manager. Never commit them, never paste
them into logs, issues or chat, and rotate any token that may have been exposed.

## Rate limits, retries and failures

* Every outgoing message passes through a minimum-interval rate limiter
  (`CTRADER_RATE_LIMIT_PER_SECOND`, default 5, matching cTrader's guidance per
  connection).
* Connection resets, TLS errors and timeouts close the socket and retry with exponential
  backoff (0.5 s doubling, capped at 8 s) up to `CTRADER_MAX_RETRIES` times, then fail.
* `ProtoErrorRes` codes `REQUEST_FREQUENCY_EXCEEDED`, `TIMEOUT_ERROR`, `INTERNAL_ERROR`,
  `SERVER_BUSY` and `MAINTENANCE` are retried; every other code fails immediately with
  `CTraderAPIError` (code and description only — never the request payload).
* Heartbeat events are ignored. Replies carrying a stale `clientMsgId` are discarded.
* In-progress candles are dropped: a bar is only used once its close time has passed.
* An empty response raises an error. No candle is ever fabricated, interpolated or
  back-filled from another source.
* Account and application auth happen once per connection; expired tokens surface as
  `CTraderAPIError`, and `GET /api/market-data/health` reports token validity without
  exposing the token.

## Health monitoring

`GET /api/market-data/health` returns provider name, simulated flag, whether the token is
present/valid, seconds until expiry, and whether the transport is enabled. Token values
are never returned.

## Data provenance

Real trendbars are stored with `source = "ctrader"` and `is_synthetic = false`.
`upsert_candles` refuses to mix them with synthetic or mock rows for the same
instrument/timeframe, so a demo series can never masquerade as broker data or vice versa.

## Verification status

The framing, handshake order, request payloads, trendbar scaling, rate limiting, retry
policy and error propagation are covered by scripted transports in
`tests/test_ctrader_transport.py` (protobuf-framed socket path) and
`tests/test_ctrader_ws_transport.py` (JSON WebSocket path).

The WebSocket path has additionally been verified against Spotware's demo proxy with a
real FP Markets demo account (2026-12-02):

* application auth (2100 → 2101) and account auth (2102 → 2103) accepted;
* the account's own symbol list returned 1004 symbols, which is where
  `CTRADER_SYMBOL_IDS` values come from (EURUSD=1, GBPUSD=2, USDJPY=4, AUDUSD=5,
  USDCHF=6, USDCAD=8, NZDUSD=12 for that broker);
* `ProtoOAGetTrendbarsReq` returned real EURUSD H1 bars (e.g. low 1.08342, high
  1.08387), which the adapter scales from integer prices and labels `source=ctrader`,
  `is_synthetic=false`.

The same credentials sent as JSON to `demo.ctraderapi.com:5035` are dropped by the proxy
(connection closed) because that port expects Protobuf. That is why
`CTRADER_TRANSPORT_KIND=websocket` is the default; keep `socket` only for protobuf
deployments and scripted tests.

Watch `GET /api/market-data/health` plus the stored `source` values on the first run
after changing the transport.

## How to test

### 1. Offline — no network, no credentials

```bash
pytest                                                   # whole suite
pytest tests/test_ctrader_ws_transport.py -v             # JSON WebSocket path (18 tests)
pytest tests/test_ctrader_transport.py -v                # protobuf-framed socket path
pytest -k ctrader -v                                     # everything cTrader
```

The scripted transports assert the request order (2100 → 2102 → 2137), the payload
allow-list (order types 2106/2108/2110/2112 are refused), heartbeat and stale-reply
handling, reconnect/backoff, rate limiting, `limit` trimming, error mapping and the
"candles are never fabricated" rule.

The suite is green: `pytest` must finish with **0 failures**. If
`tests/test_autotrader_api.py` fails, check for duplicated test definitions before
touching the routes — a stale copy that requests the `enabled` fixture while asserting
disabled behaviour shadows the real test.

### 2. Live read-only check — one command

```bash
python scripts/verify_ctrader.py                                        # EURUSD H1
python scripts/verify_ctrader.py --symbol GBPUSD --timeframe M15 --limit 50
python scripts/verify_ctrader.py --json                                 # machine-readable
```

It prints the gates, token validity, real bars and the read-only surface, then exits
`0` on success or `1` with the exact reason (gate off, missing symbol id, expired
token). It writes nothing to the database and does not need
`MARKET_DATA_PROVIDER=ctrader`.

### 3. Through the application — HTTP

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000
curl -s localhost:8000/health | python -m json.tool
curl -s localhost:8000/api/market-data/health | python -m json.tool
curl -s "localhost:8000/api/candles?symbol=EURUSD&timeframe=H1&limit=300" | head -c 400
curl -s -X POST localhost:8000/api/market-data/sync \
     -H 'content-type: application/json' -d '{"symbol":"EURUSD","timeframe":"H1","limit":300}'
curl -s "localhost:8000/api/analysis/indicators?symbol=EURUSD&timeframe=H1" | head -c 400
curl -s -o /dev/null -w '%{http_code}\n' localhost:8000/api/orders    # must print 403
```

Dashboard: <http://127.0.0.1:8000/>. After init the header badge must read
`MODE: PAPER · CTRADER`, the market header `source: ctrader`, and the notice must turn
green ("Candles are imported historical data…"). The synthetic fallback shows
`source: ctrader-mock (SIMULATED)` with an amber notice.

If every panel stays at its placeholder (`DATA: —`, empty selects, "Loading…"), the
page's inline JavaScript did not run at all — usually a syntax error in
`dashboard/index.html`, which `tests/test_dashboard_script.py` now catches with
`node --check` plus a mangled-template-literal scan. There is no build step to blame.

Automate the browser check instead of eyeballing it:

```bash
uvicorn app.main:app --port 8000 &
python scripts/check_dashboard.py                       # exit 0 = rendered, 1 = broken
python scripts/check_dashboard.py --symbol GBPUSD --timeout 90
```

It drives headless Chrome over the DevTools protocol, waits for the real state, and
fails on a placeholder badge, an empty symbol list, a missing chart canvas, a
simulated/real label mismatch, or any JavaScript exception.

### 4. What is actually stored

```bash
sqlite3 forex_autobot.db \
  "select symbol, timeframe, source, is_synthetic, count(*) from candles group by 1,2,3,4;"
```

All rows must be one source per series — storage refuses to mix synthetic and real bars.

### 5. Negative tests — prove it fails closed

```bash
CTRADER_TRANSPORT_ENABLED=false python scripts/verify_ctrader.py   # exit 1, names the gate
CTRADER_API_APPROVED=false      python scripts/verify_ctrader.py
CTRADER_IS_DEMO=false           python scripts/verify_ctrader.py   # live accounts are refused
CTRADER_ACCOUNT_ID=not-a-number python scripts/verify_ctrader.py
LIVE_TRADING_ENABLED=true       python -c "import app.config"      # startup aborts
```

Environment variables take precedence over `.env`, so these overrides never modify the
stored configuration.

### 6. Rolling back to the synthetic feed

```bash
MARKET_DATA_PROVIDER=synthetic uvicorn app.main:app --port 8000
```

The dashboard then serves the labelled simulated series again; the real bars stay in the
database untouched.

## Rules for extending the adapter

* Keep it **read-only**: trendbars and account metadata only.
* Use the minimum scope (`trendbars`).
* Respect rate limits; back off on 429/5xx-equivalent errors and surface failures instead
  of fabricating candles.
* Treat demo and live credentials as separate; only demo is supported by the safety
  configuration.
* Never add a hidden execution or position-management endpoint, and never widen
  `ALLOWED_REQUEST_TYPES` beyond market data.

## Fallback behaviour

If approval, credentials or `CTRADER_TRANSPORT_ENABLED` are missing, the platform remains
fully usable with simulated data. API responses carry `source: ctrader-mock` and
`is_synthetic: true`, and storage refuses to mix those bars with a real series for the
same instrument.
