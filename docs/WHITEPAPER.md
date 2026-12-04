# MtaaGrid Auto — Product Whitepaper

**Status:** living document · version 1.0 · applies from milestone M1
**Companion documents:** `docs/CONSTITUTION.md` (invariants),
`docs/ARCHITECTURE_AUDIT.md` (current state), `docs/SAFETY.md` (threat model),
`docs/EXECUTION.md` (execution layer).

---

## 1. What MtaaGrid Auto is

MtaaGrid Auto is a multi-broker, multi-account automated trading platform. It
started as a single-account research and paper-trading tool for seven FX pairs.
It is being extended — not replaced — into a platform where an operator can:

* register many trading accounts across several brokers,
* configure every ordinary setting from the browser,
* run an independent trading engine per account,
* watch money, risk and health from one console,
* and keep live trading locked unless it is deliberately, individually
  authorised.

The repository already contains the hard parts: a validated risk gate, a
backtest engine, a cTrader market-data and demo-execution path, an MT5 adapter
with a Windows bridge, a durable execution ledger, a runtime settings service
and a 653-test suite. The transformation adds the *platform* around them.

## 2. The three control surfaces

### 2.1 Trading Command Center

Where the operator runs trading: overview, accounts, account detail, autotrader
control, strategies, markets and symbols, open positions, orders (read-only
history plus the existing control paths), trade history, account performance,
portfolio analytics, risk, notifications, engine monitoring.

### 2.2 System Control Center

Where the operator configures the platform: general settings, environment and
deployment profile, broker configuration, account configuration, API
credentials, trading environment (broker demo/live), autotrader configuration,
strategy and indicator configuration, risk configuration, execution
configuration, trading schedules, notifications, infrastructure, workers,
gateway, security and permissions, configuration history, system logs, backup
and recovery.

### 2.3 The boundary

The Command Center may *operate* within an authorisation the System Control
Center established. It can never widen that authorisation. Concretely: no
browser control can enable live trading, and the API's editable schema contains
no key that does.

## 3. Core domain model

| Entity | Meaning |
| --- | --- |
| `BrokerConnection` | A broker endpoint for one environment: `ctrader`/`mt5` × `demo`/`live`, with non-secret settings (host, server, gateway URL). |
| `TradingAccount` | One funded account at one broker in one environment. UUID identity, owner scope, currency, strategy, symbols, execution mode, live-authorisation state. |
| `AccountCredential` | Encrypted secret blob for one account. Write-only through the API; never returned, never logged. |
| `TradingEngineRecord` | The durable registration of an account's engine: state, heartbeat, last market data, last execution, error state. |
| `ConfigurationEntry` | A partial settings document at one scope (`global`, `broker`, `account`, `engine`, `strategy`). Missing keys inherit. |
| `ConfigurationRevision` | Append-only history of every configuration write, used for audit and rollback. |
| `ExecutionRecord` / `ExecutionEvent` | The existing idempotent order ledger and its timeline. |
| `TrackedPosition` | Broker positions as reconciliation observed them. |

## 4. Configuration model

Three concepts are deliberately kept apart:

1. **Broker environment** — `ctrader_demo`, `ctrader_live`, `mt5_demo`,
   `mt5_live`. A property of the account.
2. **Deployment profile** — `development`, `test`, `staging`, `production`
   (`APP_ENV`). Changes here are deployment operations with validation and a
   restart, not a dropdown.
3. **Execution mode** — `paper`, `demo`, `live`. What an engine may do.

Precedence for any setting is:

```
global (deployment + settings store)  →  broker  →  account  →  engine  →  strategy
```

Later layers override earlier ones, field by field. The API reports the
effective value **and its source**, so "the strategy did not change" is a fact
with an address, not a guess.

## 5. Engine model

One account → one engine → one supervisor entry. States:
`STOPPED`, `STARTING`, `RUNNING`, `PAUSED`, `STOPPING`, `ERROR`, `RECOVERING`.
Each engine owns its broker session, market-data subscription, strategy
instance, risk profile, position view and metrics. Stopping an engine does not
close positions; a failure in one engine does not touch another.

M1 delivers registration and status. M4 delivers supervision and control.

## 6. Safety model (summary)

* The execution layer is opt-in and off by default.
* Demo and live are refused independently; the adapters themselves refuse live.
* A live account needs an explicit, per-account authorisation record with an
  actor, a timestamp and an acknowledgement phrase. In this build that
  authorisation cannot activate, because `LIVE_TRADING_ENABLED` remains a
  refused value — the workflow and the audit exist, the money path does not.
* Risk is enforced before submission, never after.
* Every order carries an idempotency key reserved before the broker is called.
* Unknown values are `None`, not zero.

## 7. Deployment topology

```
Ubuntu VPS                          Windows host
+--------------------------+        +----------------------------+
| FastAPI + console        |  TLS   | MT5 gateway (multi-terminal)|
| PostgreSQL (authority)   |<------>| EGM Securities + others    |
| Redis (coordination)     |        | account-scoped sessions    |
| account orchestrator     |        +----------------------------+
| cTrader workers          |
| monitoring/notifications |
+--------------------------+
```

Linux never imports `MetaTrader5`. The gateway is authenticated, encrypted and
never exposed to the public internet. Development stays on SQLite; production
refuses to boot on it.

## 8. Delivery milestones

| Milestone | Outcome |
| --- | --- |
| M1 ✅ | Multi-account foundation, configuration registry, credential encryption, environment separation, engine registration, frontend control surface, migrations, tests. |
| M2 ✅ | Complete cTrader per account: OAuth 2.0, token refresh, demo sessions, account discovery, market data, positions, reconciliation, honest verification, per-account execution seam. |
| M3 ✅ | MT5 Windows gateway: one terminal process per account, authenticated session API, per-account adapter, verification, market data, reconciliation, recovery, Windows service. |
| M4 ✅ | Independent engines: one supervised worker per account, durable state machine, start/pause/resume/stop/restart/emergency stop, per-account risk context and submission, reconciliation before resuming, console controls. |
| M5 ✅ | Advanced risk and execution management: sizing from the broker's own volume grid and pip value, notional exposure caps by symbol and currency leg, a durable per-account trading day (opening balance, equity high-water), protective policies that pause an engine and halt its account, and an account-scoped halt/release API. |
| M6 ✅ | Complete Trading Command Center: one durable snapshot (engines, accounts, orders, risk, activity), ledger analytics with unknowns excluded, account-level notification events with a no-send preview, and a Command Centre console page that opens no broker session. |
| M7 ✅ | Production deployment: process-per-engine isolation, a readiness report shared by API/CLI/entrypoint, systemd and Compose artefacts gated on a preflight, and operator drills that prove recovery and the live trading refusal. |

A milestone is complete only when its migrations run, its tests pass, its
documentation is updated and its security implications are reviewed.

## 9. What this platform will not do

* It will not place a real-money order because a UI says so.
* It will not invent a broker result, a balance or a fill.
* It will not require editing Python to add an account or change a parameter.
* It will not merge balances in different currencies without a rate.
* It will not claim 24/7 readiness without uptime evidence.

