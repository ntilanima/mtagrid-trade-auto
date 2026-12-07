# Execution layer (MT5 + cTrader), gated

> **Amended by M9 / AM-2 (2026-12-06).** AM-1 made live trading *representable*;
> AM-2 removed the four adapter-level refusals that made it *unreachable* (the
> Windows gateway, the MT5 connector, the cTrader read-only provider and the
> live autotrader). MT5 and cTrader are now first-class in **demo and live**.
> What gates real money is unchanged: the ten-condition conjunction in
> `Settings.live_trading_permitted`, the production gate, the per-broker
> transport switches, the Windows gateway's own `MT5_BRIDGE_ALLOW_LIVE`, and a
> per-account authorisation recorded with an actor and a timestamp. Read
> `docs/CONSTITUTION.md` Article 1 (AM-1, AM-2) and `docs/M9_PLAN.md`.
>
> **Amended by M8 / AM-1 (2026-12-06).** This document was written when the
> layer was *demo-only in code*. Since AM-1 a live path exists, gated by the
> ten-condition conjunction in `Settings.live_trading_permitted`, by a
> per-account live authorisation and by a released kill switch. The demo rules
> below still hold for a demo deployment — which remains the default — but any
> sentence that says "live is impossible" or "demo-only for ever" has been
> superseded. Unchanged: no HTTP order route, no funding, and
> `EXECUTION_ENABLED` stays `false` forever.

This is the only part of MtaaGrid Auto that can move money. It is off by
default, and it refuses to run without deliberate configuration. The research
platform keeps its own promise: the HTTP API still has no order route and
`EXECUTION_ENABLED` stays `false` forever.


## Why the contract changed

The repository previously stated *"there is no order-placement code path"*. That
statement was true and it is no longer universally true, so the documentation
and `safety_status()` now say the accurate thing instead:

> Broker orders are possible **only** through `app.execution`, which is disabled
> unless `EXECUTION_LAYER_ENABLED=true`, reaches a broker only when the layer
> permits that environment (demo, or live under the AM-1 conjunction), and is
> never reachable from the HTTP API.

`order_placement_available` in `/health` and `/api/meta` now reports that
capability truthfully: `false` with the default configuration, `true` only when
the layer is enabled. Every other safety test is unchanged and still passes,
because the read-only cTrader provider still has no order methods.

## Gates

| Gate | Setting | Default |
| --- | --- | --- |
| Layer off | `EXECUTION_LAYER_ENABLED=false` | off |
| Demo-only | `EXECUTION_ENVIRONMENT=demo` | demo |
| Typed confirmation | `LIVE_TRADING_ACKNOWLEDGEMENT` exactly `I ACCEPT THE RISK OF REAL-MONEY LOSS` | empty |
| Dual execution | `HYBRID_DUAL_EXECUTION=true` with `BROKER_ROUTING=hybrid` | off |
| cTrader orders | `CTRADER_EXECUTION_ENABLED=true` with `CTRADER_API_APPROVED=true` | off |
| Signal driver | `CTRADER_DEMO_AUTOTRADE_ENABLED=true` (needs the orders scope above) | off |

A live order needs the layer switch, `EXECUTION_ENVIRONMENT=live` *and* the exact
phrase. The comparison is a constant-time full-string match against a `SecretStr`,
so it cannot be satisfied by a near-miss, a prefix or the string showing up in
logs. Configuration validation rejects an inconsistent combination at start-up
rather than silently downgrading it.

`python3 -c "from app.config import settings; print(settings.execution_environment)"`
tells you which environment the process believes it is in.

## Layering

```
Strategy (app/strategies)            signal only, no broker import
  → Risk gate (app/risk/gate.py)      approves, sizes, or blocks
  → Execution engine (app/execution)  routing, rebasing, idempotency, management
      → BrokerAdapter (app/broker/base.py)
          ├── MT5Adapter        (app/broker/mt5.py)
          └── CTraderExecutionAdapter (app/broker/ctrader_execution.py)
```

`CTraderReadOnlyProvider` in `app/broker/ctrader.py` is untouched and still
cannot place, modify or close anything.

## Routing

| `BROKER_ROUTING` | Behaviour |
| --- | --- |
| `mt5_only` | MT5 only |
| `ctrader_only` | cTrader only |
| `hybrid` | the primary platform only, unless `HYBRID_DUAL_EXECUTION=true` |

Dual execution is never implicit: the same signal is not sent to both brokers
unless it is enabled, and `hybrid_dual_execution` requires `broker_routing=hybrid`.
Each broker keeps its own equity, open risk, daily counters and ledger rows.

## No assumptions across platforms

A signal's **distances** cross platforms; its **prices** do not. The engine
re-reads the entry from the target broker's quote and rebuilds the bracket:

```
risk_distance   = |signal.entry - signal.stop|
reward_distance = |signal.target - signal.entry|
entry           = quote.ask (buy) or quote.bid (sell)
stop            = entry -/+ risk_distance
target          = entry +/- reward_distance
```

Then the broker's own contract specification normalises the volume and the
prices, and the broker's own minimum stop distance is enforced.

## Idempotency

`client_order_id` is `sha256(signal_id | broker)[:37]`, so the same closed bar
and the same broker always produce the same key, including across restarts. The
key is **reserved in `execution_records` before the broker is contacted**. The
unique `(broker, client_order_id)` constraint decides, not an in-memory set.

* Reservation succeeds → the order is sent.
* Reservation fails → nothing is sent; the broker's own state is read instead.
* Ambiguous failure (timeout, connection loss) → the reservation stays open, so
  a retry reconciles and never resubmits.
* Deterministic rejection (bad volume, stop too close, symbol closed) → the
  reservation is closed as `rejected` with the broker's code.

After a restart, `reconcile(broker)` compares the open reservations with the
broker's live positions and reports `broker_only`, `local_only`, `matched` and
`unprotected`.

## Kill switch

`engine.kill_switch(reason)` refuses every new order and returns a `KILL_SWITCH`
rejection with `halted: true`. Protective management keeps working: break-even,
trailing, partial profit taking and time exits only reduce risk.

The halt is **persisted** in `execution_control` (scope `global`) and restored
when an engine is constructed, so a restart cannot silently re-arm trading. If
the record cannot be read the engine starts halted with
`CONTROL_STATE_UNAVAILABLE`. The switch can be engaged before any broker is
connected (`POST /api/autotrader/halt`), and `reconcile` should still be run
first after a restart before any new order.

The same table stores the day's trade counter, so `MAX_DAILY_TRADES` is not
reset by a restart; an unreadable counter refuses the submission
(`DAILY_STATE_UNAVAILABLE`) rather than starting again from zero.

Releasing the halt is deliberate: the caller must type the current mode name
(`demo`). `POST /api/autotrader/release` accepts it under either `confirmation`
(what the dashboard sends) or `mode` (the documented key), and answers
`400 CONFIRMATION_REQUIRED` / `400 MODE_MISMATCH` without touching the halt when
the value is missing or wrong — a confirmation the server never checks is not a
control. Omitting the request body entirely keeps the legacy scripted behaviour.

## Trade management

`engine.manage(broker, ManagementRules())` acts on the position's own R multiple:

| Rule | Default | Action |
| --- | --- | --- |
| `break_even_at_r` | 1.0 | move the stop to the entry |
| `trail_at_r` / `trail_distance_r` | 1.5 / 0.5 | trail the stop behind price |
| `partial_at_r` / `partial_fraction` | 1.0 / 0.5 | close half the position |
| `max_holding_hours` | 48 | close on timeout |

Every modification goes through the same adapter interface, so both brokers
behave the same way, and an unprotected position is reported rather than
"fixed" silently.

## MT5 backends

| `MT5_SIMULATED` / setting | Backend | Needs |
| --- | --- | --- |
| `true` (default) | `SimulatedMT5Backend` | nothing: no terminal, no credentials, any OS |
| `MT5_BRIDGE_URL` set | `MT5BridgeBackend` | an MQL5 EA bridge and `MT5_BRIDGE_TOKEN` |
| otherwise | `MT5PythonBackend` | Windows, a terminal, `MT5_LOGIN/PASSWORD/SERVER` |

`MetaTrader5` is Windows-only, so the Python backend is imported lazily and a
failure surfaces as `BrokerUnavailable` with instructions instead of an
`ImportError` at start-up. The Expert Advisor bridge is the supported way to
trade from Linux: the EA owns the terminal session, and this process only sends
orders and reads state over JSON/HTTP with retries and backoff.

## cTrader backend

`CTraderExecutionAdapter` encodes `ProtoOANewOrderReq`, `ProtoOAAmendPositionSLTPReq`,
`ProtoOAClosePositionReq` and `ProtoOAOrderCancelReq` (payload types 2106, 2110,
2111, 2108) and decodes `ProtoOAExecutionEvent` (2126), all in
`app/broker/ctrader_orders.py`. Volumes are sent in 0.01-lot units, and the stop
loss is included in the *same* message as the entry.

Reaching a real account needs a **separate Spotware approval for the orders
scope** (on top of the existing `trendbars` approval) plus
`CTRADER_EXECUTION_ENABLED=true`. Live cTrader accounts are refused.

### The orders-scope session

`app/broker/ctrader_execution_transport.py` implements the real session over
TLS, reusing the framing, pacing and error model of the read-only transport but
with its own payload allow-list:

| Payload | Type | Use |
| --- | --- | --- |
| `ProtoOAApplicationAuthReq` | 2100 | application authentication |
| `ProtoOAAccountAuthReq` | 2102 | demo account authentication |
| `ProtoOATraderReq` | 2121 | balance for the risk engine |
| `ProtoOAReconcileReq` | 2124 | open positions and pending orders |
| `ProtoOASubscribeSpotsReq` | 2127 | bid/ask for rebasing and spread limits |
| `ProtoOANewOrderReq` | 2106 | market / limit / stop entry |
| `ProtoOAAmendPositionSLTPReq` | 2110 | stop loss and take profit |
| `ProtoOAClosePositionReq` | 2111 | close, including partial |
| `ProtoOAOrderCancelReq` | 2108 | cancel a pending order |

Trendbars (2137) are **not** in that set, and funding, deposit, withdrawal and
transfer messages do not exist in either transport. A refused payload type is
rejected before a socket is opened.

Failure policy:

* Connect and authentication are retried with backoff, because nothing has been
  sent yet.
* An order is **never retried**. A dropped connection or a missing reply means
  the broker may already hold the order, so the error surfaces and the ledger's
  reservation stays open for `reconcile`.
* A non-retryable `ProtoErrorRes` becomes a `BrokerRejected` carrying its code.
* Order requests are serialised: one is in flight at a time. The reply is the
  first `ProtoOAExecutionEvent` whose `order.clientOrderId` matches the request,
  so a stop or target filling on another position mid-order is not mistaken for
  this order's answer. Fills are also recovered through `reconcile`.
* The session speaks **JSON over the WebSocket endpoint** (5036). JSON written to
  the TLS/Protobuf port (5035) is rejected by the proxy, which is why the orders
  path had never authenticated; `test_the_session_uses_the_websocket_port_not_the_protobuf_one`
  pins it.
* Volume is `lots x ProtoOASymbol.lotSize` (cents of the traded asset): 0.10 lots
  on a standard FX symbol is `1_000_000`, not `10`. A MARKET order carries
  `relativeStopLoss`/`relativeTakeProfit` because absolute stops are documented
  as unsupported for market orders.
* `ProtoHeartbeatEvent` (51) is sent at least every `CTRADER_HEARTBEAT_SECONDS`;
  a silent connection is dropped by the proxy.
* After any order, amend, close or cancel the cached account and snapshot are
  dropped, so a pre-trade position list is never served.

Set `CTRADER_EXECUTION_SIMULATED=false` to use it; the default remains the
deterministic in-memory session so tests and offline hosts never open a socket.

Status: the framing, handshake order, symbol spec, spot subscription, order
payloads, reconciliation mapping, cache invalidation, refusal list and failure
policy are covered by scripted-proxy tests in
`tests/test_ctrader_execution_transport.py`, including an end-to-end engine trade.
The session **has** authenticated against Spotware's demo proxy: see
`POST /api/ctrader/handshake`, which reads the trader, the symbol spec and a
reconcile snapshot and submits nothing. A real order still needs the separate
driver opt-in below.

## The signal-to-order driver

`ExecutionEngine.submit()` has exactly one production caller:
`app/execution/autotrade.py::run_cycle`, reached through
`POST /api/autotrader/cycle`. It requires, in order:

1. `CTRADER_DEMO_AUTOTRADE_ENABLED=true` (its own opt-in, off by default),
2. `ExecutionAuthorisation.require(ExecutionMode.DEMO)`,
3. exactly one connected broker and a released kill switch,
4. genuine (non-synthetic) candles that are not stale,
5. a signal on the newest closed bar,
6. the engine's own risk gate, unchanged.

It returns a documented refusal (`AUTOTRADE_DISABLED`, `SYNTHETIC_DATA`,
`STALE_DATA`, `NO_SIGNAL`, `INSUFFICIENT_HISTORY`, `KILL_SWITCH`,
`BROKER_NOT_CONNECTED`) instead of raising, and it can never set a side, price or
volume. `Settings` refuses to start if the opt-in is set without the orders
scope, the API approval, a demo account and `EXECUTION_ENVIRONMENT=demo`.

## Safety rules that did not change

* No funding, deposit, withdrawal or transfer call exists anywhere.
* `LIVE_TRADING_ENABLED` and `EXECUTION_ENABLED` still refuse to start when true.
* `TRADING_MODE=live` is still not a valid value.
* Every HTTP path that looks like an order, execution or funding route is still
  answered with `403 EXECUTION_UNAVAILABLE`.
* The AI layer still cannot approve or execute anything.
* The risk gate still owns approval, and a strategy cannot pass a pre-approval.
* Credentials are still `SecretStr`; no token, password or account number is
  written to a log.

## Enabling it, step by step

1. **Simulated first.** Leave `MT5_SIMULATED=true` and run the suite. Nothing
   contacts a broker, so this checks the wiring only. The exact block used for a
   demo rehearsal on this workstation:

   ```env
   EXECUTION_LAYER_ENABLED=true
   EXECUTION_ENVIRONMENT=demo
   LIVE_TRADING_ACKNOWLEDGEMENT=      # stays empty: live stays locked
   BROKER_ROUTING=mt5_only
   HYBRID_DUAL_EXECUTION=false
   MT5_SIMULATED=true                 # in-memory terminal, no host needed
   CTRADER_EXECUTION_ENABLED=false    # orders scope has its own approval
   CTRADER_EXECUTION_SIMULATED=true
   ```

   Verify it without placing anything: `GET /api/meta` must report
   `execution_layer.layer_enabled: true`, `demo_allowed: true`,
   `live_allowed: false`; `POST /api/autotrader/connect` must return a `demo`
   account; and `python scripts/check_dashboard.py --execution-panel` drives
   connect → halt → release through the dashboard. The process must be
   **restarted** after changing these values: `.env` is read at start-up, so a
   reload-on-save server keeps the old flags in memory.
2. **Paper rehearsal.** Keep `EXECUTION_LAYER_ENABLED=false` and let the paper
   service run the same signals. Compare its fills with the execution reports.
3. **Demo account, MT5 bridge.** Deploy the Expert Advisor to the demo terminal,
   set `MT5_SIMULATED=false`, `MT5_BRIDGE_URL`, `MT5_BRIDGE_TOKEN` and
   `EXECUTION_LAYER_ENABLED=true`, then `engine.connect_all()` and check
   `/health` reports `execution_layer.environment: demo`. The EA source is not in
   this repository and has to be compiled in MetaEditor.
4. **Demo account, Windows native.** On a Windows host with the terminal running,
   set `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER` and the same layer switch.
   `MT5_PASSWORD` belongs in the environment or a secret manager only.
5. **Rehearse failures.** Stop the terminal mid-session and confirm that the next
   submit is refused, that `reconcile()` reports the difference and that a retry
   does not duplicate the order.
6. **Only then** consider live: `EXECUTION_ENVIRONMENT=live` plus the exact
   `LIVE_TRADING_ACKNOWLEDGEMENT`, one account at a time, with the kill switch
   reachable and the daily loss limit set.

Never enable the layer on an account whose balance you are not prepared to lose,
and never set the switch from a shared shell history or a committed file.

## Operations checklist

```bash
# who am I trading as?
curl -s localhost:8000/health | python3 -m json.tool | sed -n '/safety/,/notice/p'

# after any restart, before the next order:
#   engine.connect_all()
#   engine.reconcile("mt5")   → clean must be true
```

`reconcile` is the first command after a restart, not the last. An unclean
report means the local ledger and the broker disagree, and the kill switch should
be engaged until the difference is explained.

## Realised P&L and the daily loss limit

The daily loss limit must not depend on something that can silently return
zero, so realised P&L is read from the broker itself, through reconciliation.

`app/execution/tracker.py` keeps two tables:

| Table | Holds |
| --- | --- |
| `tracked_positions` | every position reconciliation has seen: side, entry, stop, target, volume still open, volume closed, and how it ended |
| `broker_daily_state` | per broker and UTC day: the opening balance and the last computed realised figure |

`ExecutionEngine.sync()` refreshes the account, lists the broker's positions and
hands both to the tracker. The tracker compares that list with its open rows:

* a position it has never seen is recorded as open;
* a smaller volume is a **partial close**, and the closed volume is added;
* a position that disappeared is marked closed and kept, so the day still
  accounts for it.

The realised figure is `balance - opening_balance`. A broker balance only moves
when a position closes, so this is realised P&L without having to invent an
exit price for a position the broker closed by itself (a stop or target hit).
Floating P&L is excluded, which is what a *loss limit* should measure.

Properties worth knowing:

* The baseline is the balance at the day's **first** reconciliation, and later
  syncs never reset it. A bot started mid-day therefore counts only what
  happened after it started, rather than pretending to know the morning.
* `ExecutionEngine.sync()` calls `adapter.refresh_account()`. Both adapters cache
the connect snapshot, and that snapshot predates any close, so the balance is
re-read before it is subtracted.
* A submission **fails closed** when the baseline cannot be reconciled: the
  reservation is marked `DAILY_STATE_UNAVAILABLE` and no order is sent. Trading
  without a daily loss limit is worse than not trading.
* With a tracker configured, the legacy `realised_pnl_provider` callable is
  ignored; the broker wins over a provider.
* A per-position `realised_pnl` is filled only when the engine itself received
  the exit fill (`close_position`). It is for audit; the limit never uses it.
* `POST /api/autotrader/reconcile` returns the same figures under `daily`.

The panel shows **Realised today** with an em dash until a reconciliation has
established a baseline, so an unknown figure is never displayed as zero.

## Dashboard panel

The dashboard has one **Autotrader control panel**, backed entirely by
`/api/autotrader`. Its route names avoid every blocked segment, so the safety
middleware is unchanged and `/api/orders` and `/api/live` still return 403.

| Control | Route | Effect |
| --- | --- | --- |
| Connect | `POST /api/autotrader/connect` | opens the demo session, shows accounts |
| Halt | `POST /api/autotrader/halt` | refuses new orders, keeps protection running |
| Release halt | `POST /api/autotrader/release` | allows new orders again |
| Protective pass | `POST /api/autotrader/protect` | break-even, trail, partial, time exits |
| Reconcile | `POST /api/autotrader/reconcile` | compares the ledger with the broker |
| Disconnect | `POST /api/autotrader/disconnect` | closes the session, keeps broker positions |
| Refresh | `GET /api/autotrader` | no side effects, never connects |

The panel shows accounts (masked id, environment, balance, equity, free margin),
open positions with their stops, pending orders, exposure, orders today,
realised P&L today (from reconciliation, `—` when no baseline exists yet), the
ledger with execution errors, and warnings. It **cannot open a position**: there is
no such route, and `controls.open_position` is always `false`.

`ProtoOATrader` (the read-only account payload) publishes no equity, used margin
or free margin. The read-only account dashboard therefore shows those values as
**Unavailable**, and the cTrader execution adapter refuses to size a trade from
the balance: without a verified equity value it raises `EQUITY_UNAVAILABLE` and
does not connect. `GET /api/ctrader/readiness` reports this explicitly
(`equity_verified: false`), so demo execution stays blocked until a separately
approved equity source exists.

Above the table the panel shows two risk readouts, computed server-side by
`app/risk/readout.py` from the reconciled figures:

| Readout | Meaning |
| --- | --- |
| **Daily loss** | `used / limit` and the percentage consumed, where the limit is the day's opening balance × `DAILY_LOSS_LIMIT_PCT` and `used` is the reconciled realised loss (never a profit) |
| **Drawdown** | current equity below the day's high-water mark, which the tracker persists as `peak_equity` |

The readout cannot approve or block an order — the risk gate stays the
authority — and it never guesses: without a reconciled baseline both values
render as `—`, and the warnings say a submission would be refused. A breached
daily loss is shown in red next to a `LIMIT` marker and repeated in the
warnings.

With the execution layer disabled — the default — the panel loads in read-only
mode and says so; the control buttons are disabled rather than failing when
clicked. Account numbers are masked, and no password, token or secret is ever in
a response (a test asserts this).

### Which accounts the console shows

The Overview page carries one **Trading accounts** matrix with a row per account
this deployment can reach, so an operator does not have to infer the account
model from four different panels:

| Row | Source | Answers |
| --- | --- | --- |
| MetaTrader 5 | `GET /api/autotrader/brokers/health` for `state`, `GET /api/autotrader` for money | is the adapter connected, is the account verified demo, may it receive orders |
| cTrader | the same two endpoints | the same questions, independently answered |
| Paper account | `/api/status.paper` and `/api/paper/*` | internal ledger, simulated fills only |
| Live account | `/api/status.live_trading` and `/api/status.live_trading.blocking_reasons` | is this deployment permitted, and does *this* account carry a recorded authorisation; the engine factory builds the adapter for demo and live alike (AM-3) |

Three rules keep it honest:

1. **No broker money without a broker session.** `account` is `null` unless the
   adapter is connected, so a broker row shows `—` rather than the last balance
   the console happened to see.
2. **`routed` is shown separately from `permitted`.** Under `BROKER_ROUTING=mt5_only`
   cTrader is permitted-but-unrouted, and the badge says `NOT ROUTED` instead of
   promising an order the engine would never send.
3. **`hybrid` does not imply two orders.** The routing badge and
   `DUAL EXECUTION: ON/OFF` are always displayed together, in the header, the
   safety strip and on Broker Connections. The shell's subtitle reads the
   routing from `/api/status.execution.routing`; the previous static
   `hybrid FX` label was replaced because it claimed hybrid routing on a
   deployment configured `mt5_only`.

The safety strip's **Execution layer** cell names the brokers that would
actually take an order (`ARMED · MT5+CTRADER`), or says `NO BROKER ROUTED` when
the layer is enabled but routing, an approval or an adapter state leaves none —
an enabled layer alone is not the same as a usable order path.

### Every account must be registered (AM-4)

A broker session exists for a `trading_accounts` row and nothing else. The
deployment environment — `CTRADER_ACCOUNT_ID`, `CTRADER_ACCESS_TOKEN`,
`MT5_LOGIN` — is configuration; it used to be enough to make the panel show a
funded demo account (balance `997.86`, masked `****6696`) that the operator had
never added, and that the registry had already retired.

`app/execution/account_sessions.py` is now the single answer to *whose* adapter
is built. `POST /api/autotrader/connect` resolves each routed broker through it:

| Refusal | When | Fix the operator is given |
| --- | --- | --- |
| `ACCOUNT_NOT_REGISTERED` | no row for that broker, or none eligible | add one in Settings → Account registry, with credentials and a demo/live execution mode |
| `ACCOUNT_NOT_EXECUTABLE` | the named row is retired, disabled, `paper`/`disabled`, or has no stored credentials | fix the row; the reason is named |
| `ACCOUNT_AMBIGUOUS` | two or more eligible accounts and the request named none | name `account_id`; the console never guesses which funded account to trade |
| `ACCOUNT_BROKER_MISMATCH` | the named account belongs to the other broker | name an account of the broker being connected |
| `ACCOUNT_REGISTRY_UNAVAILABLE` | the registry could not be read | fail closed: no session is invented |

`GET /api/autotrader` carries two additions so the panel can prove it:

* `registration` — every registered account with `eligible` and a stable
  `reason` (`ELIGIBLE`, `ACCOUNT_RETIRED`, `EXECUTION_MODE_PAPER`,
  `CREDENTIALS_MISSING`, …), plus a per-broker `{registered, eligible, reason}`;
* `account_sources` — the registered account each *connected* session holds
  (`account_id`, `name`, masked account, environment).

`controls.connect` is withdrawn when no eligible account exists, and
`control_reasons.connect` says "no registered account can be traded — add one in
Settings → Account registry". `GET /api/autotrader/brokers/health` answers
`no_registered_account` for a broker with no eligible row instead of probing an
adapter built from `.env`. `app/execution/engine.py:build_adapters` (the default
adapters for a process-local engine) resolves through the same seam.

Nothing about permission moved: this decides *whose* adapter is built. The
layer switch, the live conjunction, the per-account live authorisation, the risk
gate, the kill switch and the idempotent ledger still decide at submission time.

### Five accounts, one at a time

Below the matrix sits one **Account** block with a tab per account — Paper,
cTrader demo, cTrader live, MT5 demo, MT5 live — and no "all accounts" tab.
There is deliberately no combined figure: a paper balance is an internal ledger
entry, a broker balance is broker money, and a demo result is not a live result.
A green dot marks the scope this process actually holds a *broker* session on.

| Scope id | Source | What it can honestly show |
| --- | --- | --- |
| `paper` | `/api/paper/account`, `/api/paper/positions`, `/api/paper/performance` | balance, equity, open risk, per-trade budget, win rate, profit factor, drawdown, equity curve |
| `ctrader_demo` | `GET /api/autotrader/performance` + the adapter's snapshot | balance, equity, free margin, open risk, realised today, closed trades, win rate, profit factor, realised drawdown, open positions |
| `ctrader_live` | the same endpoint, `mode=live` ledger rows only | a refusal: no balance, no performance, and the reasons below |
| `mt5_demo` | as `ctrader_demo`, independently | the same questions, independently answered |
| `mt5_live` | as `ctrader_live`, independently | a refusal |

`/api/autotrader/performance` returns `order` plus `accounts`, one entry per
scope id. A broker scope carries `active` (this process holds a session in that
environment), `account` and `open_positions` **only when active**, so a demo
balance can never appear as a live balance or the reverse.

It reads `execution_records` for rows the engine marked `closed` and sums the
money the broker reported (`profit + commission + swap`), filtered by the row's
`mode`. Five consequences are visible in the UI:

1. **The environment split is in the ledger, not the label.** Each row records
   the environment it was opened in, so `ctrader_live` reads only `mode=live`
   rows. That is why the live scope shows `CLOSED TRADES 0` while the demo scope
   shows `1` — the demo result cannot leak into it.
2. **No reconstructed equity curve.** Deposits, withdrawals, deals placed in the
   terminal by hand and corporate actions move a broker balance without leaving
   a row here, so the *Cumulative realised P&L* chart is labelled as ledger
   records and explicitly not an account equity curve.
3. **An unreported result is excluded, not zeroed.** A closed row whose
   `profit` is `NULL` is counted in `closed_positions` but in no money or ratio;
   the panel says how many were excluded (`unreported_positions`). The
   development ledger holds exactly such a row, which is why the cTrader demo
   tab reads `CLOSED TRADES 1` with `WIN RATE —`.
4. **A missing cost is flagged.** If `commission` or `swap` is `NULL` the net is
   profit-only and `costs_incomplete` says so.
5. **No session means unknown.** Balance, equity, margin and open risk render
   `—` when the adapter is not connected; open risk is the worst case if every
   broker-side stop is hit, computed with the same `pip_value_per_lot` the sizer
   uses, and a position without a stop is flagged rather than counted as safe.

A live scope is `available: false` with `reason: LIVE_TRADING_LOCKED` while the
AM-1 conjunction is incomplete. The panel states what would have to change —
`EXECUTION_ENVIRONMENT=live` with the acknowledgement phrase, the account's
recorded live authorisation and a released kill switch (and, for MT5,
`MT5_BRIDGE_ALLOW_LIVE=true` on the Windows gateway) — rather than showing
zeros, which would claim a live account is flat. An adapter refuses an account
whose reported environment disagrees with the declaration, in both directions.

### A broker equity curve, recorded rather than reconstructed

The paper curve is derived: starting balance plus each closed paper trade. A
broker curve cannot be derived that way, because a broker balance also moves for
deposits, withdrawals, deals placed in the terminal by hand and corporate
actions — none of which leave a row in `execution_records`. So broker equity is
**recorded as it is observed**:

* `broker_equity_snapshots` (migration 0009) holds one reading per account —
  `broker`, `environment`, `captured_at`, `balance`, `equity`, `margin_used`.
* `PositionTracker.sync()` writes one, throttled to
  `EQUITY_SNAPSHOT_SECONDS` (60) and pruned to `EQUITY_SNAPSHOT_LIMIT` (500) per
  account, so the table stays small and the curve stays legible.
* `load_equity_series(broker, environment)` returns them oldest first, and
  `/api/autotrader/performance` exposes them per scope as `equity_series`.

Three limits are stated in the UI rather than papered over: the readings are
per reconciliation and not a tick chart; an empty series means *nothing recorded
yet* (the card says so instead of drawing a flat line at the current balance);
and a locked scope shows no curve at all, because there is no session to observe.

Every tile on a locked scope is `—`, including *Closed trades*: zero rows in this
ledger means "none recorded here", not "the live account never traded".

### The header chip states readiness, not just "not halted"

The automation chip used to be `not kill_switch.halted`, which reads as ready
with no broker connected and the autotrade opt-in off. It is now resolved in
`app/execution/readiness.py` and served as `/api/status.automation`:

| State | Condition |
| --- | --- |
| `AUTOMATION READY` | not halted, an engine session exists, the autotrade opt-in is on, and at least one account scope is reachable **in its own environment**, permitted and routed |
| `AUTOMATION IDLE` | not halted, but a prerequisite is missing — `reasons` names it (`NO_BROKER_SESSION`, `AUTOTRADE_DISABLED`, `NO_ROUTED_ACCOUNT`) |
| `TRADING HALTED` | the kill switch is engaged; this outranks everything |

The decision is taken over the five account scopes and **paper is excluded**:
the paper ledger cannot place a broker order, so its availability says nothing
about automation (`paper_included: false` is in the payload so the exclusion is
visible rather than implied). Each broker scope is judged independently — a demo
session never makes a live scope ready, and a live scope never borrows a demo
one — and a scope that cannot be used reports the reason an operator can act on
(`NOT_ROUTED`, `LIVE_TRADING_LOCKED`, `NO_SESSION`), never the word
"PERMITTED" as a form of refusal.

The chip's tooltip carries `detail`, so "idle" always says *what* is missing
rather than just asserting a state. It also lists every account scope and the
loop's state, because the header must speak for all five accounts — the paper
ledger alone cannot answer "can this trade?".

### The scheduler is opt-in, and bypasses nothing

Nothing used to run a cycle on its own; the Automated Trading page had to be
clicked. `app/execution/scheduler.py` is that clock and only that clock:

| Setting | Default | Meaning |
| --- | --- | --- |
| `AUTOTRADE_SCHEDULER_ENABLED` | `false` | run one cycle per interval |
| `AUTOTRADE_INTERVAL_SECONDS` | `60` | 10–3600; tighter is a load problem on every broker |

Enabling it requires `CTRADER_DEMO_AUTOTRADE_ENABLED=true` — the scheduler
decides *when*, the opt-in decides *whether* — and the process refuses to start
otherwise rather than running a loop that can never act.

Each tick re-evaluates readiness and then calls the same `run_cycle()` the
endpoint uses, naming the broker it drives (the hybrid primary when it is ready,
so the choice is stable between ticks); routing and dual execution are still the
engine's decision. Consequences worth knowing:

* **a halt, a dropped bridge or a revoked approval stops the loop on the next
  beat**, not at the next restart — readiness is never captured at start-up;
* **a refusal is a normal outcome** (`NO_SIGNAL`, `STALE_DATA`, `NOT_READY:IDLE`)
  and is reported as such; a raised exception is caught, counted in `failures`
  and stored in `last_error`, and the loop continues, so a transient broker error
  cannot silently end automation while the console still says "ready";
* **the state is visible**: `/api/status.automation.scheduler` reports `enabled`,
  `running`, `interval_seconds`, `ticks`, `failures`, `last_run_at`,
  `last_reason`, `last_orders` and `last_error`, and the header chip appends
  `· LOOP` while the loop is running.

`POST /api/autotrader/cycle` still exists and is unchanged: the loop is a second
caller of the same function, not a second path to the broker.

## Lifecycle log and the Execution Centre

`execution_records` answers *"what is the state of this order now?"*. It cannot
answer *"what happened to it?"*: a signal refused by the risk gate, retried on
the next bar and then filled is one ledger row, and the refusal vanishes.

`app/execution/events.py` closes that gap with an append-only table,
`execution_events`, written by the engine at every stage:

| Stage | Written when | Example codes |
| --- | --- | --- |
| `signal` | a signal reaches the engine | `SIGNAL` |
| `submission` | the idempotency key is reserved, or a duplicate is refused | `RESERVED`, `DUPLICATE` |
| `risk` | the gate approves or refuses, or the kill switch / pause / routing stops it | `RISK_APPROVED`, `RISK_LIMIT`, `KILL_SWITCH`, `EXECUTION_PAUSED`, `RESEARCH_ONLY` |
| `authorisation` | the execution layer refuses the mode | `EXECUTION_DISABLED`, `LIVE_TRADING_REFUSED` |
| `acknowledgement` | the broker answers the request | the broker's own code |
| `position` | the broker reports a fill | `POSITION_OPENED` |
| `modification` | protective management changes a position | `BREAK_EVEN`, `TRAILING_STOP`, `PARTIAL_PROFIT` |
| `closure` | a position is closed | the broker's own code |
| `reconciliation` | a *new* mismatch is found | `BROKER_POSITION_MISSING`, `UNTRACKED_BROKER_POSITION`, `UNPROTECTED_POSITION` |

Three rules make the log trustworthy rather than decorative:

1. **Chronological, not tidied.** The reservation is committed *before* the risk
   gate runs (that ordering is what makes duplicate protection survive a crash
   mid-decision), so the events read `signal → submission → risk`. The console's
   stage tracker normalises to lifecycle order, and the event list keeps the
   real sequence.
2. **Never blocks trading.** `ExecutionEngine._event` swallows a storage
   failure, logs it, increments `execution_event_failures` and exposes
   `engine.event_error`. An audit outage must not stop a protective close.
3. **No invented history.** A ledger row written before this feature existed has
   no events; the API marks it `derived_from_ledger: true` and the console says
   so instead of drawing an inferred path. A signal refused before an order
   existed (`signal:<id>`) is shown with `has_ledger: false` rather than given a
   fabricated order id.

`GET /api/autotrader/executions?limit=&broker=&status=` is read-only and returns
each execution with its `stages`, `stages_seen`, `events`, `signal` parameters,
`latency_ms` (key reserved → last update) and a `summary` of counts. The
**Execution Centre** page renders that timeline. It has no order controls: those
stay on the Automated Trading page behind their own confirmation.

A repeated *identical* reconciliation finding is recorded once
(`ExecutionEngine._reconcile_seen`), so polling the panel does not bury the real
history in duplicates.

### De-duplication is durable

A *standing* event — a `signal` record, or a refusal whose code describes a
condition rather than an attempt (`DUPLICATE`, `KILL_SWITCH`,
`EXECUTION_PAUSED`, `RESEARCH_ONLY`, `LOW_CONFIDENCE`) — is written once per
order **per database**, not per process. The engine keeps an in-memory set as a
fast path and asks the store (`ExecutionEventStore.has()`) before appending, so
restarting the application does not re-append a refusal it already recorded.
A store that cannot answer is treated as "not recorded": the audit keeps the
event rather than silently dropping it.

### Realised commission, swap and profit

`execution_records` carries three nullable columns — `commission`, `swap`,
`profit` — and `NULL` means **the broker did not report it**. This is not
pedantry: `0.00` claims the broker charged nothing, and a console that shows
`0.00` for an unknown cost is lying to the operator.

| Source | Realised costs |
| --- | --- |
| MT5 (bridge, native or simulated terminal) | `BrokerAdapter.trade_history()` reads closed deals — `profit`, `commission`, `swap`, `fee` — and the engine sums the ones matching the closed position |
| cTrader execution scope | `ProtoOADealListReq` (2133) on the orders session. A closing deal's money lives in `closePositionDetail` (`grossProfit`, `swap`, round-trip `commission`), verified against the EGM demo account; `trade_history()` maps it to `TradeRecord` |
| A ledger row written before this feature | `NULL`, rendered as `—` |

Entry and exit legs are both reported by the broker, and the closing leg already
carries the round-trip commission, so `_realised_costs()` sums **closing legs
only** (`TradeRecord.closed`) and falls back to every matching deal only when the
broker marks none. Summing both would double count the commission — the live
data showed exactly that trap (`-0.27` entry + `-0.54` round trip).

`ExecutionEngine.close_position()` asks for the history *after* the close
succeeds, matching deals by position id. A history failure is logged and
degraded to "unknown"; it never fails a close that already happened at the
broker. A real `commission` on the entry side does arrive from the execution
event when cTrader supplies both the raw value and `moneyDigits` to scale it.

The console shows Commission, Swap and Realised P/L on every execution card,
signed, with `—` for anything unreported.

### Additive schema changes no longer quarantine data

`prepare_database()` (the local-SQLite path) now adds **missing nullable
columns in place** instead of renaming the table to `<table>_legacy_v0`. Only a
missing *required* column — which cannot be added to a table with rows without
a default — still falls back to quarantine. Production keeps using Alembic
(`0008_execution_costs` adds exactly these three columns).

## Tests

```bash
source .venv/bin/activate
pytest tests/test_execution.py -q
pytest -q          # the whole suite, including the safety invariants
```

The execution suite covers sizing and volume steps, mandatory stops, the
authorisation gates, duplicate prevention (including after a simulated broker
failure and across two store instances), hybrid routing and opt-in dual
execution, risk-gate rejection, reconciliation in both directions, management
actions, and the cTrader order encodings. All broker calls use the simulated
backends: no test needs credentials and none contacts a broker.
