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
* The **account** channel is a separate session with a separate allow-list
  (`ACCOUNT_REQUEST_TYPES` in `app/broker/ctrader_account.py`): application auth
  (2100), demo account auth (2102), `ProtoOATraderReq` (2121) and
  `ProtoOAAssetListReq` (2112). It reads the demo balance, deposit asset and
  leverage and nothing else. `ProtoOATrader` publishes **no equity or margin
  fields**, so those are returned as `null` and displayed as "Unavailable" —
  the balance is never substituted.
* Balance scaling uses `ProtoOATrader.moneyDigits` (`balance / 10**moneyDigits`).
  The deposit currency is resolved from `depositAssetId` through the asset list.
  Neither two decimal places nor USD is assumed, and the account id is masked
  before it leaves the broker layer.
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
# The signal-to-order driver. Its own opt-in, off by default: no other switch
# (market data, account monitoring, connecting, reconciling) can enable it.
CTRADER_DEMO_AUTOTRADE_ENABLED=false
# The orders session sends ProtoHeartbeatEvent at this interval.
CTRADER_HEARTBEAT_SECONDS=8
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

Health reflects a real response, never configuration:

* `GET /api/market-data/health` returns the provider name, whether the feed is
  `verified` (a real trendbar response has been received), `healthy` (verified
  **and** fresh), the last bar timestamp, the last success/attempt timestamps,
  the last error and token validity. Before the first real fetch it reports
  `verified: false`, `healthy: false` and says so, even when every credential is
  configured. A stale feed is `verified: true`, `healthy: false`.
* `GET /api/ctrader/account` returns the cached account snapshot and never opens
  a connection. `POST /api/ctrader/account/sync` opens the account-only session
  and reads `ProtoOATrader` + the asset list. `POST /api/ctrader/verify` also
  fetches genuine trendbars through the separate market-data channel.
* `GET /api/ctrader/readiness` reports every demo-execution gate. It is a
  report, not a switch, and it remains `ready: false` in this build.
* No response contains a token, client secret, password or full account id. The
  account is always masked, and broker/transport errors are scrubbed of
  credential-shaped and long numeric strings before they reach the API.

## Data provenance

Real trendbars are stored with `source = "ctrader"` and `is_synthetic = false`.
`upsert_candles` refuses to mix them with synthetic or mock rows for the same
instrument/timeframe, so a demo series can never masquerade as broker data or vice versa.

When a deployment switches from the synthetic demo feed to a real provider, the first
sync **replaces** that instrument/timeframe's synthetic series (delete, then insert) and
logs `market_data_source_migrated`; the two sources are never interleaved. Until that
replacement succeeds, `/api/candles` refuses to serve the synthetic series under the real
provider instead of silently presenting simulated prices as cTrader data. Each response
includes `source`, `last_candle_at`, `data_age_minutes`, `fresh` and `provider_verified`,
and the console shows the data source and last candle timestamp.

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

### 2026-12-03 — account channel + genuine feed

`scripts/ctrader_demo_verify.py` opened both read-only sessions against the demo proxy:

* application auth (2100 → 2101) and demo account auth (2102 → 2103) accepted;
* `ProtoOATraderRes` (2122): broker `fpmarketske`, masked account `****6696`,
  environment demo, currency `USD` resolved from the asset list, balance `1000.00`
  with `moneyDigits = 2`, leverage `1:30`;
* equity, used margin and free margin are `null` because `ProtoOATrader` publishes no
  such fields — the console shows "Unavailable" and never substitutes the balance;
* `ProtoOAGetTrendbarsRes` (2138): 5 closed EURUSD H1 candles, `source = ctrader`,
  last bar `2026-12-03T06:00:00+00:00`, 72.9 minutes old against a 180-minute limit,
  `verified = true`, `fresh = true`;
* four account requests and zero order messages were sent
  (`CTRADER_EXECUTION_ENABLED=false`, `orders_submitted = 0`).

## Known limitation: equity is not published by the read-only account payload

`ProtoOATrader` has no `equity`, `usedMargin` or `marginFree` field, and the approved
read-only allow-list deliberately excludes cash-flow, reconciliation and quote
subscription messages. The account dashboard therefore reports those values as
**Unavailable**. Demo execution remains blocked (`GET /api/ctrader/readiness` reports
`equity_verified: false`) until a separately approved, verified equity source exists.
That is intentional: sizing a trade from the balance would fabricate equity.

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
allow-list (order/amend/close/cancel types 2106, 2108, 2109, 2110 and 2111 and
cash-flow types 2143/2144 are refused; 2112 is allowed only on the separate account
channel), heartbeat and stale-reply handling, reconnect/backoff, rate limiting, `limit`
trimming, error mapping and the "candles are never fabricated" rule.

The suite is green: `pytest` must finish with **0 failures**. If
`tests/test_autotrader_api.py` fails, check for duplicated test definitions before
touching the routes — a stale copy that requests the `enabled` fixture while asserting
disabled behaviour shadows the real test.

### 2. Live read-only check — one command

```bash
python scripts/verify_ctrader.py                                        # EURUSD H1
python scripts/verify_ctrader.py --symbol GBPUSD --timeframe M15 --limit 50
python scripts/verify_ctrader.py --json                                 # machine-readable

# Account channel + genuine feed together (masked account, no orders):
python scripts/ctrader_demo_verify.py
```

`verify_ctrader.py` prints the gates, token validity, real bars and the read-only
surface, then exits `0` on success or `1` with the exact reason (gate off, missing
symbol id, expired token). `ctrader_demo_verify.py` additionally reads
`ProtoOATrader` + the asset list and verifies the account is a demo account. Neither
writes candles to the database and neither needs `MARKET_DATA_PROVIDER=ctrader`.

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

# Read-only cTrader account channel (GET never opens a socket):
curl -s localhost:8000/api/ctrader/account | python -m json.tool
curl -s -X POST localhost:8000/api/ctrader/account/sync | python -m json.tool
curl -s -X POST localhost:8000/api/ctrader/verify \
     -H 'content-type: application/json' -d '{"symbol":"EURUSD","timeframe":"H1","limit":5}' \
     | python -m json.tool
curl -s localhost:8000/api/ctrader/readiness | python -m json.tool   # ready must stay false
```

Console: <http://127.0.0.1:8000/app/> → **Broker connections**. Press
**Sync account** to read the demo account; the card shows broker, masked account,
DEMO, connection state, balance, currency, equity/used/free margin ("Unavailable"
when cTrader does not publish them), leverage and the last sync. **Verify market
data** fetches genuine candles and shows the source, row count, last candle and
freshness. **Accounts** lists the verified cTrader demo account as its own isolated
ledger next to the paper sandbox. The legacy dashboard remains at
<http://127.0.0.1:8000/dashboard>.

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
* Keep the account channel separate from both market data and orders; its
  allow-list is auth + `ProtoOATraderReq` + `ProtoOAAssetListReq` only.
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

## Orders session (demo execution path)

The orders session is a **third, independent** cTrader connection. It shares no socket
with market data and none with the read-only account monitor.

### Wire format

It is a **JSON WebSocket** session: `wss://CTRADER_HOST:CTRADER_WS_PORT` (5036). Writing
JSON to the TLS/Protobuf port (5035) makes the proxy close the socket, so an orders
session built on 5035 can never authenticate — that was a real defect, now covered by
`test_the_session_uses_the_websocket_port_not_the_protobuf_one`.

### Payload allow-list

| Purpose | Types |
|---|---|
| application auth | 2100 / 2101 |
| demo account auth | 2102 / 2103 |
| trader | 2121 / 2122 |
| asset list | 2112 / 2113 |
| symbol list / spec | 2114 / 2115, 2116 / 2117 |
| reconcile | 2124 / 2125 |
| spot subscription | 2127 / 2128, 2131 |
| unrealized P&L (equity) | 2187 / 2188 |
| heartbeat | 51 |
| orders | 2106, 2108, 2109, 2110, 2111 |
| realised deals (read-only) | **2133 / 2134** |

Funding, deposits, withdrawals and transfers are absent: there is no code path that can
encode them.

`ProtoOADealListReq` (2133) is allowed on this session but kept out of
`CTRADER_EXECUTION_REQUEST_TYPES`: it cannot change broker state, so unlike an
order it must not invalidate the position snapshot. It is the only source of
realised `profit`, `commission` and `swap` for cTrader.

### What the session derives, and how

* **Volume** — `volume = lots × ProtoOASymbol.lotSize`. cTrader counts volume in cents of
  the traded asset (`lotSize = 10,000,000` for a 100,000-unit FX lot, `minVolume =
  100,000` = 0.01 lots), so `lots × 100` is wrong by five orders of magnitude. The lot
  size and the min/max/step volumes are read from the broker via 2116, never assumed.
* **Protective stop** — absolute `stopLoss`/`takeProfit` are documented as unsupported on
  MARKET orders, so a market order carries `relativeStopLoss`/`relativeTakeProfit` (1/100,000
  of a price). The bracket travels in the same message as the entry.
* **Time in force** — protocol enum names only (`GOOD_TILL_CANCEL`,
  `IMMEDIATE_OR_CANCEL`, `FILL_OR_KILL`). A MARKET order asks for `IMMEDIATE_OR_CANCEL`.
* **Equity** — with an open position: `balance + Σ netUnrealizedPnL` from 2187. With no
  position: the balance, and the payload says so via `equity_source`.
* **Execution events** — parsed from their real shape (`executionType`, `order`, `deal`,
  `position`, `errorCode` at the top level). Replies are attributed by the
  `clientOrderId` the broker echoes, so a stop on another position filling mid-order is
  not mistaken for this order's reply.
* **Heartbeat** — `ProtoHeartbeatEvent` every `CTRADER_HEARTBEAT_SECONDS`. A silent
  connection is dropped by the proxy.

### How to prove it works without sending an order

```bash
curl -s -X POST http://127.0.0.1:8000/api/ctrader/handshake | python -m json.tool
curl -s http://127.0.0.1:8000/api/ctrader/readiness | python -m json.tool
```

The handshake authenticates the session, reads the trader, the symbol spec and a
reconcile snapshot, and caches the result. `orders_session_verified` in the readiness
report is true only after that observed handshake — never because the configuration
looks right.

### The signal-to-order driver

`CTRADER_DEMO_AUTOTRADE_ENABLED` is the only switch that lets the autotrader generate an
order by itself. It is off by default, and `Settings` refuses to start if it is set
without the orders scope, the API approval, a demo account and
`EXECUTION_ENVIRONMENT=demo`.

```bash
curl -s -X POST http://127.0.0.1:8000/api/autotrader/cycle \
  -H 'Content-Type: application/json' -d '{"symbol":"EURUSD","timeframe":"H1"}'
```

One call evaluates the newest closed bar and submits **at most one** signal. It refuses
with a documented reason (`AUTOTRADE_DISABLED`, `STALE_DATA`, `SYNTHETIC_DATA`,
`NO_SIGNAL`, `KILL_SWITCH`, …) rather than raising. A cycle can never send a side, price
or volume of its own: those come from the strategy and the risk gate.

### Manual demo ticket

`POST /api/autotrader/ticket` sends one deliberate market order on the demo
account. It exists because a strategy cycle often has nothing to do, and an
operator still needs a way to act.

```bash
curl -s -X POST http://127.0.0.1:8000/api/autotrader/ticket \
  -H 'Content-Type: application/json' \
  -d '{"symbol":"EURUSD","side":"BUY","stop_pips":20,"reward_risk":1.5,"confirmation":"demo"}'
```

It carries **no price and no volume**. The entry is the broker's own quote, the
size comes from `RISK_PER_TRADE_PCT` against the broker's equity, and the stop
is mandatory.

Guards that run *before* anything is sent (`engine.risk_preview`, the same gate
the strategy path uses):

| Guard | Setting | Refusal |
|---|---|---|
| stop floor | `CTRADER_DEMO_MIN_STOP_PIPS` (default 5) | `STOP_TOO_TIGHT` |
| per-ticket ceiling | `CTRADER_DEMO_MAX_TICKET_LOTS` (default 0.5) | `TICKET_TOO_LARGE` |
| full risk gate | spread, daily/weekly/monthly loss, exposure, duplicates | `RISK_LIMIT` |
| confirmation | the word `demo` in the body | `CONFIRMATION_REQUIRED` |

Why the stop floor exists: size is `risk / (stop_pips x pip value)`, so a 1-pip
stop inside a 0.25% budget is ~0.14 lots. That is arithmetically correct and
operationally wrong, so a ticket refuses it instead.

`POST /api/autotrader/close` flattens one position (`position_id`, `broker`,
`confirmation`). Reducing exposure does not need the ticket opt-in, but it does
need the authorisation gate.

### Protocol details learned from the live demo account

* Enums arrive **numeric** in JSON (`executionType: 3`), not as names; both are
  accepted (`2`=ORDER_ACCEPTED, `3`=ORDER_FILLED, `tradeSide` `1`=BUY `2`=SELL,
  `orderType` `1`=MARKET).
* `ProtoOAClosePositionReq.volume` is **required**; the adapter reads the open
  volume from the broker before closing.
* A rejected OA request comes back as payload **2142** (`ProtoOAErrorRes`), not
  as the common frame error (50).
* cTrader's **order id and position id are different numbers**; the ledger now
  records the position id (in the audit JSON, so it survives a restart) or a
  close could never be matched back to its row.

### Realised deal history (`ProtoOADealListReq`)

Verified against the EGM Securities demo account on 2026-12-04: the session
accepted payload **2133** and returned 13 deals from a 7-day window.

What the live message taught us — all of it now encoded, and pinned by
`tests/test_ctrader_deals.py`:

* A **closing** deal carries `closePositionDetail`, and that is where the money
  is: `grossProfit`, `swap`, `commission`, `entryPrice`, `closedVolume`. The
  deal's own `commission` on the same message is only the closing leg, so using
  both would double count. The decoder prefers the detail.
* The nested `closePositionDetail.moneyDigits` (not the envelope's) scales those
  amounts: `grossProfit: -180` with two digits is **-1.80**.
* `executionPrice` arrives as a **decimal already** (1.08215), unlike the
  int64-scaled fields around it.
* `volume`/`filledVolume` are in lot-size cents: `900000` is **0.09 lots** for a
  `lotSize` of 10,000,000.
* An **entry** deal has commission but no profit — reporting a profit there would
  invent money.
* The API bounds one request to seven days (`DEAL_LIST_MAX_PERIOD_DAYS`), so the
  adapter clamps the window instead of sending something the broker must refuse.

The records surface at `GET /api/autotrader/trade-history?days=7` (add
`include_raw=1` to see the broker's own message per deal), and
`ExecutionEngine.close_position()` uses the same records to write the realised
`profit`/`commission`/`swap` onto the ledger row after a close.

## Per-account sessions (M2)

M1 made accounts durable records. M2 gives each cTrader account its **own** OAuth
tokens and its own read-only session, instead of one credential set in `.env`:

* `app/broker/ctrader_oauth.py` — the documented authorisation URL
  (`id.ctrader.com/my/settings/openapi/grantingaccess/`) and token endpoint
  (`openapi.ctrader.com/apps/token`), code exchange and single-use refresh.
* `app/broker/ctrader_session.py` — application auth → *this account's* auth →
  trader/assets/symbols/trendbars/reconcile/deals. Its allow-list has **no order
  message**, so the read path cannot place, amend, close or cancel anything.
* `/api/ctrader/oauth/{status,authorisation,callback,token,refresh}` and
  `/api/accounts/{id}/{snapshot,discovery,symbols,candles,positions,deals,reconciliation}`.
* Verification (`POST /api/accounts/{id}/verification`) now opens that session and
  stores the observed balance, equity, used margin and capture time. Equity is
  `balance + netUnrealizedPnL` only when every open position reports one;
  `ProtoOATrader` has no `marginFree`, so free margin stays `None`.
* Discovery uses `ProtoOAGetAccountsByAccessTokenReq` **2149 / 2150** (the
  numbering comes from Spotware's published `ProtoOAPayloadType`, where the enum
  name is `PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ`).
* Execution for one account is built by `app/broker/ctrader_account_execution.py`,
  which copies the deployment settings and injects the account's identity. Every
  gate still applies: `CTRADER_EXECUTION_ENABLED`, `CTRADER_API_APPROVED`, demo
  only, and the risk/idempotency/kill-switch layers above the adapter. M4 wires
  one adapter per engine.

See [M2_PLAN.md](M2_PLAN.md) for the tests and the explicit non-claims (no live
account was exercised while building this).
