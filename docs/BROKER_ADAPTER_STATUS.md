# MtaaGrid Auto — Broker Adapter Status

Two adapters implement one interface (`app/broker/base.py:BrokerAdapter`).
Nothing above the adapter layer knows which broker it is talking to.

**Legend:** ✅ implemented and tested · 🟡 implemented, simulated only ·
⛔ deliberately unsupported · ❔ not verified against a real server

---

## 1. Capability matrix

| Capability | MT5 (`app/broker/mt5.py`) | cTrader (`app/broker/ctrader_execution.py`) |
|---|---|---|
| Connection lifecycle | ✅ | ✅ |
| Account info (masked id) | ✅ | ✅ |
| Balance / equity / margin | ✅ | ✅ |
| Symbol discovery | ✅ | ✅ (from the broker symbol map) |
| Symbol metadata (digits, pip, contract, min/max/step, min stop) | ✅ | ✅ |
| Bid/ask quotes | 🟡 simulated · ❔ bridge/native | 🟡 simulated · ❔ real socket |
| Historical candles | ⛔ (see §3) | ⛔ here; read-only trendbars live in `broker/ctrader.py` |
| Open positions | ✅ | ✅ |
| Pending orders | ✅ | ✅ |
| Order validation | ✅ | ✅ |
| Order submission | 🟡 simulated · ❔ real | 🟡 simulated · ❔ real |
| Order modification (SL/TP) | ✅ | ✅ |
| Order cancellation | ✅ | ✅ |
| Position closure (full/partial) | ✅ | ✅ |
| Trade history | ✅ (`order_result` by client id) | ✅ (`ProtoOADealListReq` 2133, verified against the EGM demo) |
| Account reconciliation | ✅ (`engine.reconcile`) | ✅ |
| Reconnection | ✅ backend level; no automatic re-login loop | ✅ connect retried; an order is never resent |

---

## 2. MT5

* **Backends:** `SimulatedMT5Backend` (default, in-memory, no socket),
  `MT5BridgeBackend` (bearer-token HTTP to the Windows bridge),
  `MT5PythonBackend` (the Windows `MetaTrader5` package).
* **Bridge:** the server `MT5BridgeBackend` talks to is implemented in
  `bridge/mt5_bridge/` and documented in
  [MT5_BRIDGE.md](MT5_BRIDGE.md) — install, security model, the state
  vocabulary and the verification checklist. It is not an MQL5 Expert Advisor:
  it runs the official `MetaTrader5` package on the Windows host.
* **Health:** `MT5Adapter.health()` reports one `state` — `connected`,
  `authenticated`, `not_authenticated`, `terminal_unavailable`,
  `bridge_unreachable`, `live_account_refused`, `account_mismatch`,
  `simulated` or `disconnected` — exposed at
  `GET /api/autotrader/brokers/health` and rendered on the Broker Connections
  page. A running process is never reported as a healthy broker.
* **Verified:** the simulated backend end to end (connect, account, quotes,
  submit, partial close, modify, cancel, reconcile) and every refusal path
  (unknown symbol, volume below minimum, non-step volume, stop inside the
  broker minimum).
* **Symbol mapping:** `MT5_SYMBOL_SUFFIX` is applied to the application symbol;
  digits, pip size, contract size, volume steps and minimum stop distance always
  come from the broker's own metadata, never from an assumption.
* **Not verified:** a real Windows terminal or a live MQL5 bridge. `MT5_SIMULATED`
  stays `true`, so no real terminal is contacted.
* **Live guard:** the bridge and native backends are only reachable when
  `MT5_SIMULATED=false`; the execution authorisation must still permit the order,
  and a live account additionally needs the exact acknowledgement phrase.

---

## 3. Why MT5 has no candle method

Historical candles are a **market-data** concern. The market-data layer owns
provenance, quality and storage; letting an execution adapter inject candles
would create a second, unvalidated price path. MT5 bars belong in a
`MarketDataProvider`, not in an adapter method.

---

## 4. cTrader — two deliberate integrations

| Module | Purpose | Orders? | Gates |
|---|---|---|---|
| `broker/ctrader.py` (`CTraderReadOnlyProvider`) | historical trendbars | **No** (`SUPPORTS_ORDER_PLACEMENT = False`) | `CTRADER_API_APPROVED` + credentials + a host that matches the declaration (demo **or** live, AM-2) + `CTRADER_TRANSPORT_ENABLED` |
| `broker/ctrader_execution.py` (`CTraderExecutionAdapter`) | orders and positions | Yes | `CTRADER_EXECUTION_ENABLED` + `CTRADER_API_APPROVED` + a host matching the declaration + (`CTRADER_EXECUTION_SIMULATED` for a demo rehearsal, or the full live conjunction + account authorisation for real money) |

* **Token lifecycle:** access and refresh tokens are `SecretStr`; expiry is
  reported by `token_status()`; an expired token fails closed instead of
  silently re-authenticating as another account. Tokens appear in no `repr`, log
  line, `health()` payload or API response.
* **Environment identification:** the cTrader host and `CTRADER_IS_DEMO` must
  agree in both directions. `CTRADER_IS_DEMO=false` (a live account) is accepted
  only with the AM-1 conjunction and `CTRADER_EXECUTION_SIMULATED=false`; the
  adapter and the configuration layer check independently.
* **Symbol mapping:** `CTRADER_SYMBOL_IDS` (`EURUSD=1,…`); an unmapped symbol is
  an explicit error, never a guess.
* **Execution backend:** `SimulatedCTraderExecutionBackend` by default
  (deterministic, in-memory). `CTRADER_EXECUTION_SIMULATED=false` opens the real
  orders-scope TLS session and requires the approval flags as well.
* **Error policy:** non-retryable API errors keep their broker code; an ambiguous
  order failure is never resent — the reservation stays open for reconciliation.
* **Verified:** the simulated session (submit/modify/close/cancel/reconcile), the
  orders-scope payload encoding and event decoding, and the read-only
  auth/trendbar flow against a fake server in tests.
* **Not verified:** a real demo order on Spotware's server. No orders-scope
  approval was used, and `CTRADER_EXECUTION_ENABLED` remains `false`.

---

## 5. Hybrid routing

| Routing | Behaviour |
|---|---|
| `mt5_only` | MT5 adapter only |
| `ctrader_only` | cTrader adapter only (requires its own approval) |
| `hybrid` | the primary adapter (`HYBRID_PRIMARY`); the secondary receives the signal only when `HYBRID_DUAL_EXECUTION=true` |

Rules that hold in every mode:

* one deterministic `client_order_id` per `(signal, broker)`, so the same signal
  can never be submitted twice to the same broker;
* prices are rebased on **each broker's own quote**; only the signal's risk and
  reward distances travel between platforms;
* risk, equity and daily counters are per broker account: a rejection on one
  account does not resize the other;
* an adapter the authorisation policy does not permit is dropped from the target
  list; if none remain, the submission raises `EXECUTION_DISABLED` with a
  per-broker reason (`CTRADER_EXECUTION_DISABLED`, …).

---

## 6. Checklist for adding an adapter

1. Implement every abstract method of `BrokerAdapter`. `_submit` is only called
   by `submit_order`, never directly.
2. Map broker payloads onto `app/broker/models.py`; never pass raw dicts upward
   (use `raw=` with `repr=False` if you must keep one for diagnostics).
3. Take every volume, price and stop rule from the broker's own metadata.
4. Refuse a live account unless the full authorisation chain permits it.
5. Never log a credential; return `AccountInfo.to_public_dict()` for display.
6. Add adapter tests with a fake transport, plus a test that a disabled
   configuration refuses construction.
7. Update this matrix and `docs/SECURITY_MODEL.md` if a new permission appears.
