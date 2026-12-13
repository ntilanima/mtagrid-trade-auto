# Live Trading Room

A monitoring surface for paper and broker **demo** accounts. It shows the real
lifecycle — scan, condition, strategy, signal, agent verdicts, risk approval,
submission, confirmed fill, position mark, exit and the resulting account state —
without becoming a second trading path.

**It cannot trade.** Every route and socket is read-only. There is no submit,
amend, close or pause-trading endpoint here; those remain on the audited REST API.
The interface never bypasses risk or execution controls.

---

## 1. What is available

| Surface | Path | Purpose |
|---|---|---|
| Console page | `/#live-trading-room` | The room itself. |
| Account list | `GET /api/trading-room/accounts` | Paper, MT5 demo and cTrader demo accounts only. Live accounts are excluded. |
| Event catalogue | `GET /api/trading-room/event-types` | The 27 lifecycle types and their severity. |
| Snapshot | `GET /api/trading-room/accounts/{id}/snapshot` | Account, engine, money, positions, tape, market monitor, agents, performance and recent events. |
| Polling fallback | `GET /api/trading-room/accounts/{id}/events?since_id=…` | The same durable stream when a socket cannot be used. |
| WebSocket | `GET /ws/trading-room?account_id=…&since_id=…` | Authenticated, account-scoped event tail plus snapshot. |

The path deliberately does **not** contain a `/live` segment: the safety middleware
forbids any request whose path contains `live`, `order`, `execute` or similar.
The page is labelled *Live Trading Room*; the transport is `/ws/trading-room`.

---

## 2. Why the stream is durable

Events are rows in `live_trading_events` (migration `0027`). The row is written by
the component that performed the transition — worker, executor, paper ledger,
agent reviewer, autonomous supervisor — **before** any browser sees it.

`id` is the cursor. It is a database sequence shared by every process and survives
a restart. A socket keeps a cursor and asks for `id > cursor`; a reconnect therefore
receives exactly the events it missed. There is no in-memory history that a
production recovery would lose, and a second worker process does not need a
broadcast bus: both read the same table.

Each payload carries:

- `id` — stream cursor (ordering, missed-event recovery)
- `event_id` — UUID (client de-duplication across a replay)
- `occurred_at` — ISO timestamp with timezone
- `account_id`, `engine_id`, `symbol`, `timeframe`
- `event_type`, `severity`, `source`
- `message`, `detail` (scrubbed JSON)
- `signal_id`, `plan_id`, `order_id`, `position_id` where applicable

Details are scrubbed **before** the insert. A key whose name looks like a
credential is replaced with `***REDACTED***`; strings pass through the existing
log scrubber. A broker token cannot reach a viewer through this table.

---

## 3. Event catalogue and where each one is written

| Event | Written by | Trigger |
|---|---|---|
| `MARKET_SCAN_STARTED` / `MARKET_SCAN_COMPLETED` | engine worker | One real tick; includes evaluated count, signals, submissions and a quote map. |
| `MARKET_CONDITION_DETECTED` | engine worker / SCOUT | The regime actually detected for the bars the strategy saw. |
| `STRATEGY_SELECTED` | engine worker | The selector's chosen strategy, confidence, reasons and rejected candidates (or the single manual strategy). |
| `SIGNAL_GENERATED` | engine worker | A strategy returned a signal; it has already been persisted. |
| `SIGNAL_REJECTED` | engine / analyst / skeptic | A signal or cycle did not become an order, with the real code and reason. |
| `ANALYST_APPROVED`, `SKEPTIC_APPROVED`, `SKEPTIC_VETOED` | `AgentReviewer` | The validated run's own status, code, message and structured output. |
| `RISK_APPROVED`, `RISK_REJECTED` | engine worker | The shared risk gate's decision, sizing and reasons. |
| `ORDER_PREPARED` | `AccountExecutionEngine` | The request is fully built and authorised, before the adapter call. |
| `ORDER_SUBMITTED` | `AccountExecutionEngine` | Immediately before the adapter is called. |
| `ORDER_ACCEPTED`, `ORDER_FILLED`, `ORDER_REJECTED` | `AccountExecutionEngine` | The adapter's actual `OrderResult`; a submitted order is never labelled filled early. |
| `POSITION_OPENED` | paper ledger / executor | A fill created a position. |
| `POSITION_UPDATED` | engine worker | A real quote mark for an open position, with floating P&L. |
| `STOP_LOSS_UPDATED`, `TAKE_PROFIT_UPDATED` | paper ledger / engine worker | A protection level actually moved. |
| `POSITION_PARTIALLY_CLOSED`, `POSITION_CLOSED` | paper ledger / engine worker | A close executed, with exit reason, price, P&L and resulting balance. |
| `ENGINE_STARTED`, `ENGINE_STOPPED` | engine worker | Worker lifecycle. |
| `ENGINE_RECOVERED` | autonomous supervisor | A restart after an unhealthy state. |
| `BROKER_DISCONNECTED`, `BROKER_RECONNECTED` | engine worker | Adapter connection state observed on startup/maintenance. |
| `MARKET_DATA_STALE` | engine worker | The data guard refused a stale/unavailable series. |
| `AUDIT`/`LOGGER` panel | read model | Counts and timestamps of persisted rows; no invented reasoning. |

**No event is created because a browser requested an update.** The snapshot read
model only reads rows that already exist.

---

## 4. WebSocket protocol

### Authentication

The browser cannot set an `Authorization` header on a WebSocket handshake, so the
credential is offered as the second subprotocol, never in the query string:

```js
new WebSocket(url, ['mtaagrid', `bearer.${accessToken || apiKey}`])
```

The same rules as `/ws/operations` apply:

- no credential when auth is required → accepted then closed `4401`
- invalid token → `4401`
- cross-site `Origin` → `4403`
- account in another owner scope → `4404` (it is indistinguishable from missing)
- a live account, or an account outside paper/demo scope → `4403`
- when authentication is not configured (local development), the socket is open,
  exactly like the HTTP API.

### Messages

Server → client:

```json
{"type":"ready","schema":1,"account_id":"…","accounts":["…"],"event_types":[…],
 "heartbeat_seconds":15,"cursor":42,"server_time":"…","user":{"id":"…","role":"…"}}
{"type":"snapshot","data":{…}}
{"type":"missed","events":[…],"cursor":57}
{"type":"events","events":[…],"cursor":58,"count":1}
{"type":"heartbeat","cursor":58,"last_event_at":"…","server_time":"…"}
{"type":"pong","cursor":58,"server_time":"…"}
{"type":"filtered","types":["ORDER_FILLED"],"symbol":"EURUSD","cursor":58}
```

Client → server:

```json
{"type":"ping"}
{"type":"filter","types":["ORDER_FILLED","POSITION_CLOSED"],"symbol":"EURUSD"}
{"type":"resume","since_id":57}
```

`account_id` is fixed for the life of the socket; changing accounts opens a new
socket so the authorization decision cannot be mutated after the handshake.

### Recovery and duplicates

- The client stores `cursor`. On reconnect it sends `?since_id=<cursor>`.
- The server sends the current snapshot, then a `missed` batch, then live
  `events`.
- Every event has both `id` (cursor) and `event_id` (UUID). The browser keeps a
  `Set` of `event_id`s and drops anything it has already rendered.
- The cursor is exclusive (`id > cursor`), so a replayed boundary row is not sent
  twice by the server either.

### Backpressure and health

- Events are fetched in batches of 200. A full batch is processed immediately, so
  a slow viewer falls behind rather than silently losing rows.
- The server sends a heartbeat every 15 seconds with the current cursor and last
  event time. The browser pings every 20 seconds and force-reconnects a socket
  silent for 50 seconds.
- A close other than `4401/4403/4404` reconnects with exponential backoff and
  jitter. `online` and `visibilitychange` wake a dead socket.
- The page keeps the last snapshot visible while disconnected and shows the
  disconnection; it does not synthesize activity.

### Multiple processes

Workers write to the shared database. Each socket tails that database, so a
delivery does not depend on the process that produced the event holding the
socket. This is proved by `test_an_event_published_by_another_process_is_delivered`,
which publishes from a separate interpreter and receives it on an open socket.

---

## 5. Snapshot contents

`account_snapshot()` composes, for one account:

- **Account/connection** — name, type (`PAPER`, `MT5 DEMO`, `cTRADER DEMO`),
  broker, environment, execution mode, currency, leverage, strategy, symbols,
  timeframes.
- **Engine** — state, desired state, live flag, heartbeat, last market data, last
  execution, error state.
- **Money** — balance, equity, free/used margin, floating, realised, daily P&L,
  withdrawable and margin level. A broker field the broker did not report is
  `null`, never `0`.
- **Positions** — symbol, side, strategy, entry/current price, SL/TP, size,
  floating P&L, current risk, holding duration, last update, status.
- **Execution tape** — requested and confirmed fill separately, average price,
  filled quantity, slippage/spread when the adapter reported them, commission,
  time, broker/simulator label and position.
- **Market monitor** — stored candles for the account's symbols, bid/ask from the
  configured spread, regime/strategy events, scan time, source, freshness and
  opportunity status. A missing candle is `unavailable`, not a made-up price.
- **Agents** — the last real event per source and its structured `output`; LOGGER
  reports persisted-row counts.
- **Performance** — paper ledger metrics, or broker-realised results the
  application recorded. The two are never combined unless the user chooses the
  all-accounts view, which groups money by currency.
- **Recent events and cursor** — history that survives a refresh.

For a broker account the read model opens **one** broker session on snapshot, not
on every poll. The live updates after that come from events.


---

## 6. Frontend

`frontend/src/pages/LiveTradingRoom.jsx` and
`frontend/src/lib/liveTrading.js` implement:

- Live/disconnected indicator, cursor, last event time and reconnect button.
- Account filter: All accounts, Paper, MT5 Demo, cTrader Demo; account selector.
- Event filters by type, symbol and free-text search; pause/resume display only.
- Expandable events with the full scrubbed detail and related IDs.
- Open positions with expandable lifecycle, live price/floating P&L merging from
  `POSITION_UPDATED`, and live removal on `POSITION_CLOSED`.
- Execution tape merged from `ORDER_*` events; a row is only `CONFIRMED` when the
  `ORDER_FILLED` event arrived.
- Market monitor with live quotes from `MARKET_SCAN_COMPLETED`.
- Agent panel fed by real events, not prose.
- Live performance and closed trades merged from position-close events.
- `AUTONOMOUS — WAITING` when the engine is healthy but has no position or recent
  signal; `DISABLED`, `STARTING`, `PAUSED`, `ERROR` otherwise.
- Clear empty states: an idle engine is healthy, not an error.

---

## 7. Evidence

Backend tests:

```text
tests/test_live_events.py                10 passed
tests/test_live_event_integration.py      3 passed
tests/test_live_api.py                    5 passed
tests/test_live_ws.py                    12 passed
tests/test_migrations.py                  head 0027 + live_trading_events
tests/test_console_shell.py               nav parses 24 pages
tests/test_console_smoke.py               builds/serves, route live-trading-room h1
```

The socket suite covers connection, authentication, invalid token, cross-site
origin, account isolation, account-owner refusal, live-account refusal, event
delivery, two simultaneous clients, persistence across a fresh connection,
reconnect-missed recovery, filters/ping, and multi-process delivery.

The integration suite proves the worker publishes the real order lifecycle
(`ENGINE_STARTED` → scan → condition → strategy → signal → risk → submitted →
accepted → filled → position opened → position updated) and an automatic stop
publishes `POSITION_CLOSED` with the actual reason and resulting balance.

Manual staging verification (paper + cTrader demo, 2026-12-11):

```text
GET /api/trading-room/accounts       200, 3 accounts (paper, MT5 demo, cTrader demo)
GET …/snapshot (paper)               200, balance 5000, 8 monitored instruments
GET …/snapshot (cTrader demo)        200, balance/equity from the broker session,
                                     2 monitored instruments, empty agent panel
GET …/snapshot (MT5 demo)            200, balance/equity null with
                                     MT5_GATEWAY_NOT_CONFIGURED — no invented value
WS /ws/trading-room                   ready → snapshot → published event → events
Engine start → 8 s → snapshot         state RUNNING, desired RUNNING, live true,
                                     AUTONOMOUS — WAITING, 0 positions
Engine events                        MARKET_SCAN_STARTED/COMPLETED,
                                     MARKET_CONDITION_DETECTED, STRATEGY_SELECTED,
                                     SIGNAL_GENERATED, ANALYST_APPROVED,
                                     SKEPTIC_APPROVED, RISK_APPROVED, then
                                     SIGNAL_REJECTED (SLIPPAGE / SIGNAL_EXPIRED)
Engine stop → snapshot                STOPPED, balance 5000, 0 positions
```

This was the pre-repair symptom: signals reached the agents and risk gate but
were refused by an off-by-one-bar expiry and by a quote taken from the wrong
timeframe. Section 10 records the root causes, the repair and the successful
paper lifecycle (two confirmed simulated fills) after the fix.

`npm run build` passes. `tests/test_console_smoke.py` renders the page in a real
browser (headless Chromium) with no console errors.

---

## 8. Limitations

1. **Broker-demo end-to-end** has not been exercised with a live MT5/cTrader demo
   order in this change. The execution adapter path is shared, and the snapshot was
   read from the configured cTrader demo; a broker fill still needs a manual demo
   rehearsal. Paper is fully exercised.
2. **cTrader free/used margin** is `null` when the broker snapshot does not report
   it. The UI shows an em dash; it does not estimate.
3. **Agent reasoning** is shown only as the structured `AgentRun.output`/`code`
   the backend produced. There is no narrative reasoning field, and the UI does not
   invent one.
4. **`POSITION_PARTIALLY_CLOSED` for broker accounts** is emitted from the
   management action; the broker adapter does not expose a separate partial-fill
   confirmation payload beyond the order result.
5. **The all-accounts view** is stream + per-account overview by design; it does
   not open every broker book at once. Select one account for the full panels.
6. **Retention** is not scheduled by this page. `prune_events(keep_days=30,
   keep_max=50_000)` exists for an operator/cron job; manual pruning was not run.
7. **Frontend interaction** is verified by build + headless smoke, not by an
   automated browser suite asserting every expand/filter interaction.

## 9. Safety posture

- No live trading is enabled; live accounts are refused by the room.
- No fake trades, prices or market events are produced for the interface.
- Paper fills are labelled `PAPER / SIMULATED`; broker demo fills are labelled
  `MT5 DEMO` / `cTRADER DEMO`.
- Credentials never enter event details, snapshots or the WebSocket.
- The room cannot submit, amend, close, pause or resume trading.


---

## 10. Diagnostic repair — 2026-12-11

### Root causes and fixes

1. **Signals expired at their bar close.** `expiry_for()` returned
   `bar_time + one timeframe`, but `bar_time` is the bar's **open**. The engine
   only sees a closed bar at `open + one timeframe`, so every signal was already
   expired when processed. It now expires at `bar_time + two timeframes`: the
   close plus the following bar, and a late scan still produces a precise
   `SIGNAL_EXPIRED` refusal.
2. **False slippage across timeframes.** The paper adapter quoted the account's
   first timeframe (often M1) while comparing it with an H1/D1 entry. That
   produced the 8–27 pip `SLIPPAGE` refusals. The worker and executor now attach
   the signal timeframe before quoting; `PaperExecutionAdapter.quote_for()` is
   used for position marks. A quote and its plan now refer to the same series.
3. **Stale data could still become a plan.** The worker passed no reference
   clock to `DataGuard` unless a flag was set, and the guard allowed three bar
   intervals. The worker now always supplies `now`; freshness is measured from
   the newest **closed** bar and allows one interval, so a missing close is
   refused. The market-data service also syncs after 1.25 intervals instead of 2.
4. **The market monitor showed the wrong series.** It used the first configured
   timeframe (M1) and measured age from the bar's open. It now uses H1 when
   available, reports bar open, bar close, receive and quote timestamps, a data
   class (`LIVE`, `HISTORICAL`, `SIMULATED`, `UNAVAILABLE`), a freshness
   threshold and a stale reason. Stored closes are explicitly a historical
   basis, never labelled live. `/api/status` now also measures age from the
   closed bar and exposes `source_age_minutes`, so the top strip no longer
   calls a 115-minute-old bar *open* “115 minutes old”.
5. **RISK_APPROVED existed in the stream but the RISK panel was empty.** The
   panel grouped by event `source`; risk events come from the engine worker.
   Grouping is now by event type (`RISK_*` → RISK, `ORDER_*`/`POSITION_*` →
   EXECUTOR), and events carry engine, plan and signal ids. The agent UI renders
   readable decisions and evidence with the raw audit JSON in a disclosure.
6. **Metrics said “unavailable” without explaining why.** Exposure for a
   readable empty book is now `0.00`, not unknown; broker demo performance now
   uses the broker's 7-day deals when available; each money/performance field
   carries `measured`, `unavailable`, `not_reported`, `not_calculated` or
   `not_applicable`. MT5 with no gateway keeps null values and says so.
7. **Status conflated the socket with trading.** The page now has seven
   independent indicators: event stream, account connection, engine desired
   state, actual engine state, execution availability, market-data
   connectivity and freshness. “LIVE” is no longer used for the socket; it says
   `STREAM CONNECTED`. Execution availability comes from the same per-account
   readiness gates as `/api/accounts/{id}/readiness` (paper, MT5 and cTrader).
8. **Execution visibility had no prepared/acknowledged stages.** A new durable
   `ORDER_PREPARED` event is written before submission; the tape exposes a
   signal → risk → prepared → submitted → acknowledged → filled → position
   timeline. `FILLED` still requires the adapter's `OrderResult`.

### Evidence

Paper E2E on staging with a fresh account after the repair:

```text
start engine (paper)                 RUNNING, desired RUNNING, live true
market monitor                       EURUSD H1 HISTORICAL, close 18.4 min, FRESH
signal → risk → prepared → submitted → accepted → filled
positions                            2 open (EURUSD SELL 0.05, GBPUSD SELL 0.04)
account                              balance 5000.00, equity 4999.55,
                                     floating -0.45, used margin 105.56
agent panels                         SCOUT DISCOVERED, ANALYST/SKEPTIC/RISK APPROVED,
                                     EXECUTOR FILLED, LOGGER PERSISTING
execution tape                       2 rows, PAPER / SIMULATED, CONFIRMED
```

Broker demo snapshot:

```text
cTrader demo   connected, balance/equity 994.77, realised -3.09 (7 broker deals),
               free/used margin Not reported, execution UNAVAILABLE because
               CTRADER_EXECUTION_ENABLED is off and symbol ids are not discovered
MT5 demo       unavailable, balance/equity null, execution UNAVAILABLE:
               MT5_BRIDGE_URL/TOKEN not configured — no fabricated number
```

Tests added: `tests/test_signal_lifecycle_repair.py` (expiry, timeframe-aware
quote, no false slippage, stale worker refusal), agent/account isolation and
zero-exposure assertions in `test_live_events.py`, and broker-demo-unavailable
state in `test_live_api.py`. The existing socket suite covers reconnect,
persistence, isolation and multi-process delivery.

### Remaining blockers after repair

- A real broker-demo order has **not** been submitted; cTrader execution is
  disabled by configuration, and MT5 has no gateway. The room correctly says
  UNAVAILABLE rather than implying a demo fill.
- cTrader margin fields remain unavailable when the broker does not report them.
- The monitor shows one primary (H1) series per instrument; the engine evaluates
  all configured timeframes, and the event stream is the per-timeframe record.
