# M3 — MT5 Windows gateway (multi-account)

**Goal.** Turn the single-terminal MT5 bridge into a gateway that runs **one
terminal process per account**, serves each account over an authenticated
channel, and gives the Linux platform a real per-account adapter, verification,
market data and reconciliation — with live accounts refused by code.

**Why a process per account.** The official ``MetaTrader5`` package keeps one
terminal connection per process. Two accounts in one process would mean one of
them silently borrowing the other's login. A child process per account makes
that impossible and contains a crash to one account.

---

## Delivered

### Gateway (Windows host, `bridge/`)

| Piece | What it does |
| --- | --- |
| `accounts.py` | Validates one session request: account id, numeric login, server allow-list, symbol allow-list, optional terminal-root containment, **demo only** |
| `worker.py` | One child process per account; a fixed JSON command vocabulary; refuses to die on a single failed call; rebuilds the broker's refusal type on the parent side |
| `manager.py` | One session per account id; **login cannot change under a running worker**; session cap; idle reaping; a dead/hung worker becomes `ERROR` and is stopped, never silently replaced |
| `app.py` | `/accounts` and `/accounts/{id}/{status,account,symbols,quote,candles,positions,orders,history,order,modify,close,cancel,reconcile}` behind the existing bearer token; legacy single-account routes kept |
| `terminal.py` | Adds `candles()` (`copy_rates_from_pos`, forming bar dropped) to the existing `send/modify/close/cancel/history` surface and its re-verified demo guard |
| `service.py` | Windows service (`pywin32`) or `--foreground`; one HTTP process supervising the workers |
| `settings.py` | `MT5_BRIDGE_MAX_SESSIONS`, `_IDLE_TTL_SECONDS`, `_ALLOWED_SERVERS`, `_TERMINAL_ROOT`; a default account is now optional |

### Linux platform (`app/`)

| Piece | What it does |
| --- | --- |
| `broker/mt5_gateway.py` | HTTP client: bearer token, per-account paths, 5xx retry for reads, **no retry for an order**, gateway codes mapped onto `BrokerError` types |
| `broker/mt5_account.py` | `MT5AccountAdapter` for one demo account: session creation from stored credentials, `InstrumentSpec` from the broker's contract, quotes, positions, pending orders, order/modify/close/cancel, history, health; `mt5_execution_readiness()` names every gate |
| `accounts/verification.py` | `MT5Verifier` reads a real snapshot through the gateway and reports `unsupported` when no gateway is configured |
| `accounts/session_service.py` | Routes MT5 snapshots, symbols, candles, positions, deals, session health, discovery and reconciliation through the gateway |
| `api/routes_accounts.py` | `readiness` now dispatches per broker; the MT5 gates are explicit |

### Console

*The Broker session* panel works for MT5 without OAuth controls: snapshot,
symbols, positions, deals, reconcile, session diagnostics and readiness. A
missing gateway is reported as `MT5_GATEWAY_NOT_CONFIGURED`, not as an empty
balance.

---

## Acceptance criteria and evidence

| # | Criterion | Evidence |
| --- | --- | --- |
| 1 | Several accounts run at once, isolated | `test_two_accounts_get_independent_workers_and_routing`, `test_connect_creates_the_session_with_the_account_credentials` |
| 2 | A worker can never switch account identity | `test_a_session_cannot_change_login_underneath_its_worker` + terminal re-verification on every trade |
| 3 | A live account is refused before any connection | `test_a_live_environment_is_refused_before_a_worker_exists`, `test_a_live_account_is_refused_before_a_client_is_used`, verifier `..._refuses_live_before_contacting_the_gateway` |
| 4 | One crashed worker cannot take down the gateway | `test_a_dead_worker_marks_its_session_as_error`, idle reaping test |
| 5 | The gateway is reachable only with the token | existing bridge token tests + new `/accounts` route tests |
| 6 | An order is never retried (no duplicates) | `test_an_order_is_never_retried` |
| 7 | Market data is the broker's, not synthetic | `test_candles_drop_the_forming_bar_and_keep_broker_values`, `test_candles_are_labelled_as_broker_data` |
| 8 | Verification persists a real snapshot | `test_service_persists_an_mt5_snapshot` (balance, equity, currency, masked login) |
| 9 | Readiness names the missing gate | `test_readiness_names_every_gate`, `test_api_readiness_for_mt5_names_the_gateway` |
| 10 | No regression | full suite green (see below) |

### Verification commands

```bash
.venv/bin/python -m pytest tests/test_mt5_gateway_bridge.py \
    tests/test_mt5_gateway_client.py tests/test_mt5_account_adapter.py \
    tests/test_mt5_session_service.py tests/test_mt5_bridge.py
.venv/bin/python -m pytest          # whole suite
cd frontend && npm run build
```

---

## What M3 does **not** prove (honest limits)

* **No MetaTrader 5 terminal was contacted while building this.** The package is
  Windows-only and this workspace is Linux. The gateway's terminal logic is
  exercised against a fake `MetaTrader5` module (as the existing suite already
  did), and the Linux side against a scripted gateway. A real demo run needs a
  Windows host: see `docs/MT5_BRIDGE.md` and the operator checklist there.
* **The Windows service was not installed.** `service.py` is import-guarded so it
  loads on Linux; installing/starting it is a Windows step.
* **Live accounts remain locked** (`LIVE_TRADING_ENABLED` is a refused value).
* **Engine wiring is M4.** The per-account adapter exists and is tested; one
  engine per account deciding *when* to call it is the next milestone.
* **Redis is still unused**; sessions are per-request and the gateway reaps idle
  workers.

---

## Security review note

* Credentials travel from the encrypted account store to the gateway over the
  authenticated channel, live only in the worker's memory, and are never logged
  or returned. The gateway persists no credential.
* A terminal path must be absolute and, when `MT5_BRIDGE_TERMINAL_ROOT` is set,
  inside that directory — a request cannot point the gateway at an arbitrary
  executable.
* Server and symbol allow-lists are enforced before a process is started.
* An order is a single attempt at the transport level; the ledger above it owns
  idempotency.
* Live is refused three times over: at request validation, in the Linux adapter,
  and by the terminal's own re-verification before any trade.
