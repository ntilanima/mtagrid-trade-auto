# Paper accounts — an independent virtual broker

**Status:** implemented · applies from migration `0026` · companion documents
`docs/CONSTITUTION.md` (Article 1 and 4), `docs/WHITEPAPER.md` (§3, §4) and
`docs/EXECUTION.md`.

---

## 1. What a paper account is

A paper account is a **normal registered trading account** whose broker is the
platform itself:

| Property | Value |
| --- | --- |
| `TradingAccount.broker` | `paper` |
| `TradingAccount.environment` | `demo` (a paper account has no live side) |
| `TradingAccount.execution_mode` | `paper` |
| engine adapter | `app.paper.adapter.PaperExecutionAdapter` |
| price source | stored / provider candles plus the configured spread |
| money | `paper_accounts` + `paper_transactions`, labelled `PAPER` |

It is *not* the backtester and *not* the sandbox at `/api/paper/*`. The sandbox is
still the deployment-level simulation driven by `POST /api/paper/tick`; a paper
account has an identity, an owner scope, an engine, a virtual wallet and its own
book. Existing accounts created before this change with
`execution_mode = paper` (whatever broker row they carried) keep working and are
treated as paper accounts by the wallet and the console.

A legacy sandbox row is **adopted in place** on boot
(`app.paper.wallet.migrate_paper_ledgers`): the same `paper_accounts.id`, trades,
positions and balance become a registered paper account. A single canonical
sandbox is adopted even when it has no trades yet, so the operator keeps one
opening account rather than finding a duplicate; when several sandboxes exist,
only one with history is adopted. Nothing is deleted or duplicated.

## 2. The virtual wallet and its immutable ledger

`paper_transactions` is the cash account. Every movement records:

`transaction_id`, `reference`, `account_id`, `transaction_type`, signed `amount`,
`currency`, `previous_balance`, `resulting_balance`, `status`, `initiated_by`,
`description`, optional `idempotency_key`, `group_id`, related trade/position and
`created_at`.

| Type | Written by | Meaning |
| --- | --- | --- |
| `INITIAL_CAPITAL` | ledger creation | opening simulated capital |
| `DEPOSIT` | wallet credit | virtual funds added |
| `WITHDRAWAL` | wallet debit | virtual funds removed |
| `ADJUSTMENT` / `CORRECTION` | operator, migration, reset, rounding | traceable correction |
| `TRADE_PNL` | closed trade | realised gross trading result |
| `COMMISSION` | closed trade | simulated commission (negative) |
| `SWAP` | closed trade | simulated financing (negative) |

**Invariant:** for every paper ledger,

```
paper_accounts.balance == SUM(paper_transactions.amount)   (status = COMPLETED)
```

`PaperWallet.reconcile()` and `GET /api/paper/accounts/{id}/reconciliation`
report both sides and the difference.

**Append-only.** SQLAlchemy `before_update`/`before_delete` events on
`PaperTransaction` raise `ImmutableLedgerError`. A correction is a new
`ADJUSTMENT`/`CORRECTION` row with its own reference; a completed row is never
edited or deleted.

Deposits are **not** trading profit. `realised_pnl`, `trading_pnl`,
`deposits_total`, `withdrawals_total`, `commissions_total` and `swaps_total` are
reported separately.

## 3. Deposit and withdrawal rules

* Amount must be finite, positive, two decimal places, within
  `PAPER_WALLET_MAX_AMOUNT` and in the account currency.
* Ownership is verified through the account's `owner_scope`;
  an account outside the caller's scope answers 404.
* A withdrawal caps at `min(balance, equity - used_margin)`: margin reserved by
  open positions and any floating loss are protected first.
* Balance changes are a compare-and-set on the stored balance inside one database
  transaction with the ledger entry, so a lost race retries instead of
  overwriting and concurrent withdrawals cannot overdraw.
* An optional `idempotency_key` makes a double-submitted form return the first
  movement instead of crediting twice.
* Every response is `virtual: true`, `label: PAPER`, and carries the virtual-funds
  warning. `confirm: true` is required by the HTTP layer.

### Why the API says `credit`/`debit`

`app/safety.py` refuses any request path containing `deposit`, `withdrawal`,
`funding`, `transfer`, `orders`, `execute` or `live`, and
`tests/test_migrations.py::test_no_route_exposes_a_forbidden_path` enforces it.
That guard is not relaxed for a virtual account. The routes are therefore
`/api/paper/accounts/{id}/wallet/credit` and `/wallet/debit`; the ledger row and
the console still say **DEPOSIT** and **WITHDRAWAL**, and both are labelled
virtual.

## 4. Paper execution engine

`PaperExecutionAdapter` + `PaperLedger` simulate a broker:

* market, limit and stop orders; buy and sell;
* entry at ask + adverse slippage for a buy, bid − slippage for a sell;
* configured spread, commission per lot, swap per lot per day;
* instrument-specific contract size, pip size and volume grid
  (`XAUUSD` is 100 oz, not 100,000 units);
* margin at the account's leverage; `INSUFFICIENT_MARGIN` refuses an entry;
* stop-loss, take-profit, gap exits, partial and full closure, position
  modification, trailing/break-even via the shared maintenance path;
* a simulated margin call (`paper_stop_out_level_pct`);
* pending orders are swept against stored bars, never against a live socket;
* execution latency is recorded as `latency_ms` rather than sleeping an engine.

Every order/fill is labelled `PAPER`/`PAPER_FILL`/`PAPER_PENDING` and carries no
broker order id. The adapter never imports or calls an MT5 or cTrader order
function; `tests/test_paper_engine.py` and
`tests/test_paper_autonomous_cycle.py` assert `reaches_broker is False`.

## 5. Autonomous lifecycle

`POST /api/accounts` with `broker: paper` creates the registry row, the virtual
ledger and its `INITIAL_CAPITAL`, and registers one `STOPPED` engine.

Enabling autonomous trading (`POST /api/autonomous/accounts/{id}/enable`) sets
`desired_state = RUNNING` and starts the supervised worker. The worker then:

1. settles pending orders and open positions against stored bars;
2. scans the account's symbols (or the market universe in AUTOMATIC mode);
3. evaluates the selected strategies (AUTOMATIC / MANUAL / HYBRID);
4. runs the shared agent cycle when enabled (SCOUT → ANALYST → SKEPTIC → RISK →
   EXECUTOR → LOGGER) and the risk gate;
5. fills approved orders through `PaperExecutionAdapter`;
6. manages stops, targets, trailing/break-even and timeouts;
7. records the result and continues scanning.

Waiting is a healthy state (`PAPER — WAITING`); it is not `ERROR`. The
`AutonomousTradingService` reconciles on boot, restores `desired_state`, recovers
`ERROR`/`STOPPED` workers with a bounded retry budget and keeps one worker per
account. Open positions, the balance and the ledger live in the database, so a
restart resumes management rather than starting from zero.

## 6. Multiple accounts and isolation

Every lookup is by `paper_accounts.trading_account_id` (unique), and every
position/trade/order/ledger row is scoped by `account_id`. There is no shared
balance and no fallback: a second paper account cannot read or spend the first's
money, and a paper account cannot reach a broker account's session.

## 7. Migration and safety

* Migration `0026` creates `paper_transactions`, adds
  `paper_accounts.last_activity_at`, and backfills each existing ledger once
  (`INITIAL_CAPITAL`, plus one `ADJUSTMENT` when a retained balance differs).
* The boot path runs the same backfill and adopts a legacy sandbox with history
  in place. Both are idempotent; neither deletes a trade, position or ledger row.
* `LIVE_TRADING_ENABLED=false` and `CTRADER_EXECUTION_ENABLED=false` are kept;
  the kill switch and every production guard are untouched. The paper path has no
  broker call to gate. (The workspace `.env` carried the cTrader flag as `true`;
  it was tightened to `false` with a timestamped backup, and a restart is needed
  for a running process to read it.)
* Backtests and historical replay keep separate records and cannot move a paper
  balance. Forward paper results are the only ones reported here.


## 8. Test evidence

```bash
pytest tests/test_paper_wallet.py tests/test_paper_account_api.py \
       tests/test_paper_autonomous_cycle.py tests/test_paper.py \
       tests/test_paper_ledger.py tests/test_paper_adapter.py \
       tests/test_paper_engine.py -q
```

The suites cover: creation, configurable capital, deposit, withdrawal,
excessive/zero/negative/NaN amounts, margin protection with open positions,
floating-loss protection, concurrent withdrawal, idempotent double-submit,
immutability, balance reconciliation, equity/margin, two-account isolation,
untouched-ledger recapitalisation and its lock after activity, legacy
backfill/adoption idempotency, duplicate-close prevention, the API confirmation
rule, the full
autonomous cycle (scan → risk → fill → restart → automatic stop exit → balance →
ledger), and continuing to scan after an exit.

## 9. Capability classification

| Capability | Status | Evidence |
| --- | --- | --- |
| PAPER account identity, registry, owner scope, engine | **WORKING** | `test_paper_wallet.py::test_a_paper_account_is_created…`, API creation test |
| Configurable starting capital | **WORKING** | `test_initial_capital_is_configuration_not_a_literal` |
| Virtual deposit / withdrawal | **WORKING** | wallet + API tests |
| Immutable ledger + per-category accounting | **WORKING** | immutability and reconciliation tests |
| Overdraft and concurrent-withdrawal protection | **WORKING** | margin, floating-loss and threaded tests |
| Balance, equity, free/used margin, floating/realised P&L | **WORKING** | ledger/margin tests; live values from `PaperLedger` |
| PAPER execution (market/limit/stop, costs, partial close) | **WORKING** | `test_paper_ledger.py`, `test_paper_adapter.py` |
| Automatic stop/target exit and restart recovery | **WORKING** | `test_paper_autonomous_cycle.py` |
| Autonomous engine start/enable/disable and durable intent | **WORKING** | autonomous API/service tests; engine record persists |
| Multi-account isolation | **WORKING** | wallet and cycle isolation tests |
| Shared agents/strategy selection on the paper path | **PARTIAL** | the shared cycle is wired and tested elsewhere; the paper E2E uses a deterministic strategy to prove the fill/risk/exit path |
| Multi-provider market data (MT5/cTrader/historical/synthetic) | **WORKING** (existing) | `app.market_data` provider abstraction; synthetic is labelled |
| Backtesting / historical replay separation | **WORKING** (existing) | separate tables and ledgers |
| Frontend wallet, ledger and autonomous controls | **PARTIAL** | built and compiling; browser UX not exercised by the Python suite |

Nothing in the table is claimed from a screenshot or a route returning 200: each
row names a test that fails if the behaviour regresses.

### Staging deployment check

On the staging PostgreSQL deployment, a `pg_dump` backup was taken
(`backups/forex_pre_paper_wallet_*.dump`), Alembic was upgraded `0024 → 0026`,
and the existing `$5,000` sandbox ledger was adopted **in place** (same
`paper_accounts.id`) as a registered `PAPER` account with a `STOPPED` engine.
Live API checks returned 200 for the account, positions, transactions and
reconciliation; a virtual 1.00 credit then 1.00 debit left the balance at
5,000.00, `reconciled: true`, and two traceable entries; enabling, pausing and
disabling moved the engine RUNNING → PAUSED → STOPPED. The deployment sandbox
remains a separate manual-tick ledger and is labelled `SANDBOX` in the console.

