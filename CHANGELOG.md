# Changelog

Newest first. The project records what was **verified**, not what was attempted;
where something is unproven it says so.

---

## [Unreleased] — Engine starts blocked by configuration

**The defect.** With `CTRADER_EXECUTION_ENABLED=false` (the documented default)
and a demo cTrader account whose engine `desired_state` was `RUNNING`, the
supervisor built no adapter, recorded `state=ERROR`, `last_error="startup failed:
BrokerNotConfigured: cTrader execution is disabled…"`, sent an `engine_error`
notification, logged a full traceback, and the autonomous monitor repeated the
attempt every interval until the five-attempt budget was spent. The API process
itself stayed up; the engine was misreported as broken.

**What changed.** A start refused by *configuration* — `BrokerNotConfigured`
(missing orders-scope approval, bridge, credential or symbol map),
`BrokerUnavailable`, `LiveTradingRefused`, or an `AccountError` from the registry
— is now classified as **blocked**, not failed:

* the supervisor and the process runner leave the record `STOPPED` with
  `desired_state` intact, `pause_reason = "blocked: CODE: reason"`, the message in
  `last_error`, and the owner claim released;
* no `engine_error` notification is sent and the refusal is logged once, as a
  warning (`engine_start_blocked` / `engine_process_blocked`);
* `EngineSupervisor` raises `SupervisorError(blocked=True, code=<broker code>)`,
  so `POST /api/engines/{id}/start` answers 409 with the reason;
* the autonomous service reports the engine under `reconcile()["blocked"]`, not
  `failed`, and `health_check()` skips a blocked STOPPED record
  (`blocked_left`) instead of spending its recovery budget or clearing intent;
* `CTraderExecutionAdapter` names its two refusals `CTRADER_EXECUTION_DISABLED`
  and `CTRADER_API_NOT_APPROVED`; the process runner exits `5` for a blocked
  start; the Engines table labels the row `BLOCKED`.

A `BrokerConnectionError` is deliberately still a failed start: an unreachable
broker can come back and is worth retrying. A successful start clears the marker.

**Observed.** Reproduced against a copy of the staging database (thread runner,
`CTRADER_EXECUTION_ENABLED=false`, `BROKER_ROUTING=ctrader_only`, cTrader demo
engine wanted RUNNING): boot logged one `engine_start_blocked` warning, the
record read `STOPPED` / want `RUNNING` / `blocked: CTRADER_EXECUTION_DISABLED: …`,
and a 30-second run produced no second attempt, no traceback and no `ERROR`.

**Tests.** `test_engine_supervisor` (a configuration refusal leaves STOPPED and
releases the claim; a later successful start clears the marker),
`test_autonomous_service` (blocked bucket, and no health-check retry),
`test_engine_process_mode` (exit 5 with a STOPPED record). Full backend suite
green.

---

## [Unreleased] — Live Trading Room diagnostic repair

**Root causes fixed.** Signal expiry was one bar too early (`bar_time` is the
bar *open*, so a closed-bar signal expired at its close); the paper adapter
quoted the account's first timeframe (often M1) while comparing it to an H1/D1
entry, producing false 8–27 pip slippage refusals; the engine only asked the
data guard for a freshness verdict when a flag was enabled, and the guard allowed
three missed bars; the market monitor displayed M1 while the signals were H1+ and
measured age from the bar open; the RISK panel grouped events by `source` instead
of event type; and metrics did not distinguish zero from unavailable.

**What changed.** `expiry_for()` now gives a signal the following bar;
timeframe-aware paper quotes are used for admission and position marks; the
engine always supplies a clock and rejects a missing closed bar; the monitor
reports bar open/close, receive and quote timestamps, a data class and a stale
reason; `ORDER_PREPARED` and the full signal→fill→position timeline are exposed;
the seven status indicators are independent and use the per-account readiness
gates; broker demo performance uses actual deals when available. Paper E2E now
produces confirmed simulated fills, and cTrader/MT5 correctly report execution
UNAVAILABLE rather than implying a demo order.

**Tests.** New `tests/test_signal_lifecycle_repair.py`; expanded live event/API
tests for agent isolation, zero exposure, status indicators and broker-demo
unavailability. Full backend suite passes.

---

## [Unreleased] — Live Trading Room

**What was added.** A dedicated console page (`/#live-trading-room`) that watches
the real lifecycle for paper, MT5 demo and cTrader demo accounts: scan, market
condition, strategy selection, signal, SCOUT/ANALYST/SKEPTIC output, shared risk
approval, order submission, confirmed fill, position marks, exits and the resulting
balance. It is read-only and cannot trade.

**How it is real.** Lifecycle events are rows in `live_trading_events` (migration
`0027`), written by the worker, executor, paper ledger, agent reviewer and
autonomous supervisor at the moment each action happens. The row id is a shared
cursor; an authenticated `/ws/trading-room` socket asks for `id > cursor` and
receives exactly what a reconnect missed. A browser request never creates an event,
and nothing is broadcast from process memory.

**Evidence.** `tests/test_live_events.py`, `test_live_event_integration.py`,
`test_live_api.py` and `test_live_ws.py` (30 tests) cover persistence, scrubbing,
account isolation, auth, invalid token, cross-site origin, owner/live-account
refusal, two simultaneous clients, reconnect recovery, filters, confirmed fills,
position updates, automatic exits and a separate-process publisher. Console smoke
renders the new route in headless Chromium; `npm run build` passes. A manual paper
engine cycle on staging produced scan → condition → strategy → signal → analyst →
skeptic → risk approval, then executor refusals (`SLIPPAGE`, `SIGNAL_EXPIRED`) with
no order event and an unchanged balance — the room correctly showed no trade.

**Limits.** A broker-demo fill still needs a manual demo rehearsal; cTrader margin
fields remain `null` when the broker does not report them. See
[docs/LIVE_TRADING_ROOM.md](docs/LIVE_TRADING_ROOM.md) §8.

---

## [Unreleased] — The Paper Account becomes a virtual brokerage account

**What was wrong.** The paper account was a `$5,000`-shaped ledger row with
positions. It had no deposits, no withdrawals, no financial transaction history,
no immutable evidence that a balance was what it claimed, and its `realised_pnl`
was `balance − starting_balance` — so a deposit would have been reported as
trading profit. A paper account was also only a *mode* on a broker row, so the
console could offer to "read the broker" for an account that has no broker.

**What it is now.** `broker = "paper"` is a first-class registry value. A paper
account has its own virtual capital, immutable financial ledger, balance, equity,
free/used margin, floating and realised P&L, deposits and withdrawals, positions,
orders, engine, risk configuration, history and performance analytics. It runs
the same scan → agents → risk → execute → manage → exit lifecycle as a demo
account; only the adapter differs: `PaperExecutionAdapter` instead of a broker
socket. See `docs/PAPER_ACCOUNT.md`.

### Added — `paper_transactions`, an append-only financial ledger
* `INITIAL_CAPITAL`, `DEPOSIT`, `WITHDRAWAL`, `ADJUSTMENT`, `CORRECTION`,
  `TRADE_PNL`, `COMMISSION`, `SWAP`, each with a unique reference, previous and
  resulting balance, actor, timestamp and optional idempotency key.
* Invariant: `paper_accounts.balance == SUM(amount of completed entries)`.
  `PaperWallet.reconcile()` exposes both sides and the difference.
* `before_update`/`before_delete` raise `ImmutableLedgerError`: a correction is a
  new row, never an edit.
* Closed trades now write their P&L, commission and swap components separately;
  a sub-cent rounding difference is its own `ADJUSTMENT`.

### Added — virtual wallet (`app/paper/wallet.py`)
* `deposit`, `withdraw`, `adjust`, idempotent double-submit, amount/currency/
  ceiling validation and per-category totals.
* Withdrawable = `min(balance, equity − used_margin)`: margin reserved by open
  positions and any floating loss are protected first.
* A compare-and-set on the stored balance inside the same transaction as the
  ledger row: concurrent withdrawals retry instead of overdrawing. Tested with
  two threads on a 1,000 wallet.
* A full close claims the position with a compare-and-set
  (`status = OPEN -> CLOSED`), so an engine settle racing a manual close cannot
  book the same exit twice; the loser rolls back with `POSITION_CLOSED`.

### Added — API and console
* `GET /api/paper/accounts`, `GET /api/paper/accounts/{id}` (and positions,
  order-book, trades, performance, transactions, reconciliation).
* `POST /api/paper/accounts/{id}/wallet/credit|debit|adjust`, requiring
  `confirm: true`. The paths say **credit/debit** because the safety middleware
  refuses `deposit`, `withdrawal`, `funding` and `transfer` paths and that guard
  is not relaxed for a virtual account; the ledger and the UI say **DEPOSIT** and
  **WITHDRAWAL** and label both virtual.
* The Accounts page renders the paper account's balance, equity, margins,
  deposits, withdrawals, drawdown, positions, order book, closed trades,
  performance and virtual ledger, with amount-confirmation dialogs and
  enable/pause/resume/disable autonomous controls.

### Changed — accounting that cannot flatter a deposit
* `realised_pnl` is the sum of closed-trade P&L, not `balance − starting`.
  Deposits, withdrawals and adjustments are reported as capital movements.
* Account registry payloads carry `is_paper`, `account_type: "PAPER"` and a
  `paper` summary read from that account's own ledger.
* Creating a `paper` account rejects a live environment or a non-paper execution
  mode, needs no credentials, and provisions the ledger and `INITIAL_CAPITAL`
  atomically with the account. An untouched ledger can be re-based from the
  account settings (recorded as a `CORRECTION`); once it has any deposit,
  withdrawal, trade or order, capital is changed through the wallet instead.
* Reset keeps the financial ledger: it writes an `ADJUSTMENT` and clears only the
  simulated position/trade book.

### Migration (0026) and legacy data
* `paper_transactions` is created, `paper_accounts.last_activity_at` added, and
  each existing ledger backfilled once with `INITIAL_CAPITAL` plus one
  `ADJUSTMENT` if a retained balance differs.
* A legacy sandbox is adopted **in place** into the account registry (same ledger
  row, same trades, same balance) with a `STOPPED` engine. A single canonical
  sandbox is adopted even before its first trade, so the operator does not end up
  with a duplicate opening account; when several sandboxes exist, one with
  history is adopted and empty duplicates stay sandboxes. Idempotent on every
  boot.
* Nothing is deleted, no balance is rewritten, the backtester keeps its own
  ledger, and no unrelated service or volume is touched.

### Unchanged by design
`LIVE_TRADING_ENABLED` and the live conjunction are untouched, the kill switch
and production guards are untouched, and `PaperExecutionAdapter` has no broker
call to gate. `CTRADER_EXECUTION_ENABLED` is `false` in the workspace `.env`
(a timestamped `.env` backup was taken before the change); a restart is required
for a running process to read it. No paper-account feature depends on it.

### Verified
`pytest tests/test_paper_wallet.py tests/test_paper_account_api.py
tests/test_paper_autonomous_cycle.py tests/test_paper.py
tests/test_paper_ledger.py tests/test_paper_adapter.py
tests/test_paper_engine.py -q` — 70 tests, all passing; the frontend production
build succeeds. The autonomous cycle test creates a funded paper account, enables
its engine, fills a simulated position, restarts the worker, lets a stop close the
trade, and asserts the balance, registry snapshot, per-category ledger and the
second account's untouched book.

**Deployment evidence (staging PostgreSQL).** A `pg_dump` backup was taken
before the schema change (`backups/forex_pre_paper_wallet_*.dump`), Alembic was
upgraded `0024 → 0026`, and the existing sandbox ledger was adopted in place into
a registered `PAPER` account with its $5,000 balance and a `STOPPED` engine. Live
requests then returned 200 for the account, positions, transactions and
reconciliation; a 1.00 virtual credit followed by a 1.00 virtual withdrawal left
the balance at 5,000.00 with `reconciled: true` and two traceable entries; and
enable → pause → disable moved the engine through RUNNING → PAUSED → STOPPED.

---


**The finding.** The notification layer declared 26 events but had only **13 call
sites** in the backend: settings writes, account registration and edits, credential
writes, live-authorisation decisions, kill-switch engage and release, quote-feed
start/stop, backtests and refused sign-ins were all **silent**. Delivery was also
gated by an explicit event list in the runtime settings, so even a correctly
emitted new event would have been suppressed by policy until somebody remembered
to add it there too.

**.env from the browser.** Rotating a bot token or a cTrader secret meant a shell
session. The repository already had the safe half of that feature — an atomic,
timestamped-backup environment writer used by the MT5 transport panel, admin-gated
and audited — so this extends that path to a narrow, allowlisted set of
infrastructure secrets and refuses the rest by name.

### Added — `TELEGRAM_ADMIN_CHAT_ID` (a recipient, not an authority)
* When set, **every** message is also delivered to the admin's own chat, beside
  `TELEGRAM_CHAT_ID`. Two targets, one event; the same chat configured twice is
  deduplicated; an admin-only deployment still sends.
* A delivery that succeeded on one channel and failed on the other is recorded as
  **`partial`** with the failing chat named. "delivered" would hide a broken admin
  phone and "failed" would hide the message that did arrive.

### Changed — `deliver_all`, so nothing is filtered by omission
* `NotificationSettings.deliver_all` defaults **on**: every emitted event is sent.
  The explicit list stays as a fallback filter and now names the new events, so
  turning `deliver_all` off does not silently drop them.

### Added — nineteen events, emitted where the change actually happens
`settings_changed`, `settings_reset`, `config_rollback`, `account_registered`,
`account_updated`, `account_retired`, `account_credentials_written`,
`account_credentials_cleared`, `live_authorisation_granted`,
`live_authorisation_requested`, `live_authorisation_revoked`,
`kill_switch_released`, `quote_feed_started`, `quote_feed_stopped`,
`deployment_secret_changed`, `mt5_transport_changed`, `auth_login_failed`,
`auth_account_locked`, `backtest_completed` — and `kill_switch` now actually fires
from `/autotrader/halt`, which had never announced itself.

* Credential writes announce **field names and the last-four hint**, never a value.
* A live-authorisation request the deployment refuses is its own event
  (`live_authorisation_requested`), not a success dressed up as one.
* A refused sign-in announces the email (the target) and the device, never the
  password.

### Added — `app/deployment/env_secrets.py`, `POST /api/deployment/secrets`
* **Allowlist:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`,
  `TELEGRAM_ADMIN_CHAT_ID`, `AUTH_TELEGRAM_BOT_TOKEN`, `CTRADER_CLIENT_ID`,
  `CTRADER_CLIENT_SECRET`, `CTRADER_ACCESS_TOKEN`, `CTRADER_REFRESH_TOKEN`,
  `CTRADER_ACCOUNT_ID`.
* **Refused by name**, with the reason rendered in the console:
  `LIVE_TRADING_ENABLED`, `EXECUTION_LAYER_ENABLED`, `EXECUTION_ENVIRONMENT`,
  `LIVE_TRADING_ACKNOWLEDGEMENT`, `API_AUTH_ENABLED`, `APP_ENV`,
  `MT5_LIVE_TRADING_ENABLED`, `CTRADER_IS_DEMO`, `EXECUTION_ENABLED`, and the
  bootstrap roots `API_KEY`, `AUTH_JWT_SECRET`, `CREDENTIAL_ENCRYPTION_KEY`,
  `DATABASE_URL`. Article 1.2 says no browser control exists for conditions 1–7; a
  session that can mint its own `API_KEY` has found one anyway.
* **Write-only:** `GET` answers `configured`, a 12-character fingerprint and a
  `****last4` mask. The preview payload does not carry the value either — the first
  cut did, and a test caught it.
* **Atomic + reversible:** the same `rewrite_env` writer as the MT5 panel, with a
  timestamped backup per call, a `restart_required` answer, an audit row carrying
  actor and fingerprints, and a Telegram notice naming the keys.
* Validation before any write: per-key format (numeric chat ids, a client-id
  charset), minimum length for secrets, single-line values only, clearing by
  submitting an empty value.

### Added — Settings → **Deployment secrets** (`DeploymentSecretsPanel.jsx`)
* One row per rotatable key with `SET`/`EMPTY`, fingerprint and `ENV FILE`/`PROCESS`
  origin; password inputs; **Validate change** (writes nothing) then **Write to
  environment file**; the plan renders every refusal with its reason, and the
  protected list is shown rather than hidden.

### Amended — `docs/CONSTITUTION.md` Article 3 (AM-3)
* New clause 3.7 records the single browser-writable exception: its allowlist, its
  write-only rule, its named refusals and its `restart_required` semantics. It
  explicitly does not weaken 3.3 — nothing here can arm execution.

### Corrected — the Telegram panel hid the reason and cleared the chat id
* A save always sent `chat_id`, so pressing **Save** with the box empty (a token
  rotation, a verification toggle) **erased** the stored chat id. It is now sent
  only when it differs from the saved value, matching what the API already did for
  tokens.
* The test result showed `code` but not `message`, so `TELEGRAM_API_REFUSED` — a
  wrapper for *any* refusal — was the only clue. It now shows Telegram's own
  sentence plus a **Fix:** line: the bot's own id ("the bot can't send messages to
  the bot"), `chat not found` ("press Start"), a blocked bot, or a revoked token.
* **`GET /api/telegram/chats`** and a **Detect chat id** button: reads the ids
  Telegram already knows from `getUpdates`, so the chat id is copied rather than
  guessed. A bot cannot open a conversation, and "chat not found" is
  indistinguishable from a typo without this.
* Verified against the live bot: `chat not found`/`403` reproduces exactly as
  `TELEGRAM_API_REFUSED`; `getUpdates` answered **0 chats**, i.e. the bot had never
  been started — the actual reason no test could deliver.

### Not built, and why
* **`LIVE_TRADING_ENABLED` and its siblings stay out of reach.** "Admin can change
  even `.env`" cannot include the seven conditions that authorise real money
  without deleting Article 1.1/1.2; the console refuses them by name instead of
  quietly omitting them.
* **No arbitrary environment editing.** A free-form `KEY=value` box would let a typo
  rewrite `DATABASE_URL` and brick the process with no undo. The allowlist *is* the
  feature.
* **No hot application.** A process setting cannot change underneath itself, so the
  panel and the API both say `restart_required`.

### Verified
* `pytest tests/test_deployment_secrets.py` — the posture payload never contains a
  value; every protected key is refused with the file unchanged; a rotation writes
  atomically, keeps a backup, leaves unrelated lines (including
  `LIVE_TRADING_ENABLED=false`) alone and answers `restart_required`; a bad format
  and an unknown key are refused before any write; the route answers 409
  `DEPLOYMENT_SECRET_REFUSED` for a protected key and writes nothing on a check.
* `pytest tests/test_notifications.py` — the admin chat is a second recipient, the
  same chat is not messaged twice, a half-broken pair reports `partial`, an
  admin-only chat enables delivery, and `deliver_all` defaults on with the new
  events in the filter list.
* `pytest tests/test_notification_wiring.py` — start/stop/failure still announce
  correctly, now scoped to the engine's own events so adding an event cannot fail a
  test that is about engines.
* `npm run build`; the full suite green.

---

## [Unreleased] — XAUUSD and M1: a symbol with its own lot size, a frame with a bounded history

**The finding.** The platform was FX-shaped in three places that only look like
formatting:

1. **one global contract size.** `app/risk/sizing.py` multiplied a single
   `contract_size` (100,000) by the instrument's pip size. For gold that values one
   pip at **$10,000** instead of $10 and sizes every gold trade a thousand times too
   large — the trade would be refused as "below the minimum", which reads as a risk
   verdict rather than a unit bug;
2. **a formatting guess.** Three console pages decided decimals with
   `symbol.includes('JPY') ? 3 : 5`, which prints gold as `3,950.00000` and turns a
   $0.35 spread into `0.0 p`;
3. **an anchor that cannot shrink.** Synthetic candles are generated from a fixed
   2024 epoch and then tailed to `limit` — fine for H1 (12,000 bars), a million-plus
   bars for M1 on **every** request.

**What "adding a symbol" now means.** It is one edit in
`app/market_data/instruments.py`, and the rest follows: `/api/meta` publishes the
table, the console formats from it, sizing prices it, and the synthetic feed knows
its level.

### Added — `app/market_data/instruments.py`
* **XAUUSD** — 100 troy ounces a lot, two decimals, pip 0.10. At those units a $0.10
  move on one lot is $10, the same as one FX pip, so a "$5 stop" is 50 pips and not
  500, and a broker spread of 0.30 reads as 3 pips inside the ticket schema's 0–20
  bound.
* **M1** — `TIMEFRAMES["M1"] = 1`, first in reading order.
* **`Instrument.contract_size`** — in the table, not in one setting: 100,000 for a
  pair, 100 for gold. The broker's own spec agrees: `lot_size_cents: 10000` for
  XAUUSD is 100 ounces.

### Changed — pricing and the simulated brokers
* `risk/sizing.py` (`pip_value_per_lot`, `size_position`) and
  `risk/account_sizing.py` (`_quote_of` fallback) now use the instrument's contract
  size. The notional follows: 0.10 lots of XAUUSD is $39,500 of metal, not $395M.
* The **simulated MT5 terminal** and the **simulated cTrader session** advertised
  `config.contract_size` for every symbol. They now advertise the instrument's, so
  per-account sizing — which prefers the broker's spec — cannot read 100,000 back
  for gold. The simulated cTrader *close* resolves the contract from the symbol
  behind the position id for the same reason: a gold close would otherwise book a
  thousand times the profit while `instruments()` advertised 100.

### Added — `frontend/src/lib/instruments.js`, and `/api/meta.instruments`
* `meta.instruments[]` = `{symbol, base, quote, digits, pip_size, contract_size}`.
* The console reads it through one module instead of guessing from the ticker:
  Overview (chart digits, watchlist bid/ask/spread), Live Market (digits, spread),
  Market Intelligence (axis digits).
* Signals, Backtesting and Trade Terminal now take their timeframe list from
  `meta.timeframes`, so M1 appears in each of them without a second edit.

### Added — `app/broker/ctrader_protocol.py`
* **M1 was refused by this repository, not by the broker.** The trendbar map started
  at M5, although `ProtoOATrendbarPeriod` counts from M1 = 1. `/api/candles?
  symbol=EURUSD&timeframe=M1` now answers with real bars (`source: ctrader`,
  200 bars, no synthetic substitution) instead of "cTrader does not provide 'M1'".

### Changed — synthetic feed, and one scan that cannot take the board down
* `_BASE_PRICE`/`_HOURLY_VOL` gained XAUUSD (labelled synthetic like every row).
* Sub-five-minute frames generate a **bounded** recent window (6,000 bars) instead of
  a 2024-anchored million. Slower frames are byte-identical, so an H1 bar keeps the
  same price forever; an M1 bar is stable for a given `(end, limit)` window, and the
  test pins both halves.
* `AnalysisService.scan_many` isolates a per-symbol data failure: a broker without
  gold used to make `/api/analysis/scan` answer **503**, hiding the seven symbols
  that worked. The failing row now carries `error` and **no** risk verdict, and
  `/api/analysis/scan` counts it under `failed` — never rolled into
  `approved`/`blocked` to keep the arithmetic tidy.

### Defaults
* `SYMBOLS=…,XAUUSD` and `TIMEFRAMES=M1,…` in `app/config.py` and `.env.example`,
  with a note that a broker which does not serve gold should drop it from the list.

### Not changed, and why
* **Strategy timeframe declarations.** The registry still says the EMA strategy
  supports M15+. Nothing enforces that list — the gate validates a timeframe against
  `TIMEFRAMES` — so M1 is *scannable* with any strategy. That gap predates this
  change (M5 was already outside most strategies' declarations) and is now visible;
  enforcing it is a separate change with its own effect on existing scans.
* **The broker's symbol table.** Whether a broker carries `XAUUSD` and `m1` is its
  answer, not this repository's: an unlisted instrument is reported as unlisted, and a
  symbol with no configured broker id is reported with the instruction to set one
  (`CTRADER_SYMBOL_IDS`). This deployment's broker does list gold (id 41), so the
  mapping was added; a broker that does not would say so.

### Verified
* `pytest` — **full suite green** (the run used while developing this entry ended
  `exit=0`; it includes the four new assertions below).
* `test_gold_is_priced_on_its_own_contract_size` — one gold pip = **$10**, a $5 stop
  = 50 pips, 0.10 lots, notional **$39,500**.
* `test_one_minute_frames_are_bounded_and_reproducible` — M1 on gold: 300 rows, valid
  OHLC, two decimals, identical on a second call.
* `test_meta_lists_instruments_and_safety` — the API publishes the registry, and the
  XAUUSD row is exactly `{digits: 2, pip_size: 0.1, contract_size: 100.0}`.
* `test_gold_on_one_minute_is_served_and_labelled` — `/api/candles?symbol=XAUUSD&
  timeframe=M1` answers 200 with two-decimal closes and the synthetic label.
* `test_only_the_instruments_the_platform_models_are_kept` / `test_unknown_instruments_are_refused_not_guessed`
  — gold is now modelled (kept, resolvable at 100 oz); an index is still refused.
* `npm run build`, and the console re-rendered in headless Chrome against the running
  API with **0 exceptions, 0 console errors, 0 non-2xx** (that process predates this
  change, so it also proves the console's no-`instruments` fallback path).

### Verified against the running deployment, not only in tests
* `GET /api/meta` — `symbols` now ends `…,NZDUSD,XAUUSD`; `timeframes` starts `M1,…`;
  `instruments` carries the table.
* `GET /api/candles?symbol=EURUSD&timeframe=M1` — **200 real bars, `source: ctrader`**.
* `GET /api/candles?symbol=XAUUSD&timeframe=H1` — **50 real bars**, last close 3771.81,
  `is_synthetic: false`. Gold M1: 200 bars, `2026-12-07T07:46 → 11:05`.
* `GET /api/analysis/indicators?symbol=XAUUSD&timeframe=M1` — 200 series points, EMA20
  3770.39537, RSI14 46.46, `indicator_as_of` 11:05 UTC.
* The console, in headless Chrome: the chart select lists all eight symbols, `M1`
  loads gold from the broker, the strip reads `O 3776.18 H 3778.44 L 3776.47 C 3777.61
  RSI(14) 55.6`, pivots read `SUPPORT 3630.69 / RESISTANCE 3778.04`, the EMA cell reads
  `3760.92 / 3730.06 / 3638.97` at **two decimals**, the time axis reads 09:48 / 10:28 /
  11:07, and the run had **0 exceptions, 0 console errors, 0 non-2xx responses**.

### One number this table decides differently from the broker
* The broker's own `XAUUSD` spec reports `pip_position: 2`, i.e. a pip of **0.01**.
  This table prices a pip at **0.10** — $10 a lot, the same as one FX pip — because a
  pip of 0.01 would print a routine 30-pip gold spread and put every gold ticket
  outside the 0–20 `spread_pips` bound. Lot sizing is unaffected either way: it comes
  from `contract_size x pip_size` and the stop distance in price, which cancel.

### Deployment note (resolved)
`CTRADER_SYMBOL_IDS` in this deployment's `.env` listed only the seven pairs. The
broker's own symbol table (read through `GET /api/accounts/{id}/symbols?symbols=XAUUSD`)
answers `symbol_id: 41, digits: 2, lot_size_cents: 10000, listed: true` — so gold was
mapped as `XAUUSD=41` and now serves real candles. A broker that does not list gold
reports it as unlisted; nothing is guessed. The running API process had to be reloaded
for the environment change to take effect, and `/api/meta` also requires that reload to
stop advertising the old instrument list.

---

## [Unreleased] — Overview: money at a glance, one symbol's market context, and the newest recorded events

**The finding.** Overview answered *"which accounts exist and what may each do?"* and
nothing else: no money tile row, no chart, no activity. Three of the four blocks the
reference console carries could be built from endpoints that already existed. The
fourth — a "subsystem health and adapter boundary" block — was **not** added, because
the page, the account matrix and Broker Connections already answer that question and a
third copy is a third place to keep true.

**Two payload facts decided the shape.** `/api/candles` returns `open/high/low/close/
volume/source` and **no indicator column**, while `/api/analysis/indicators` returns the
same bars **plus** `ema20/50/200`, `rsi14`, `macd_hist` and a snapshot. And
`/api/quotes` answers `running:false` with an empty map until the operator starts the
read-only session, because opening a broker session is an action.

### Changed — `frontend/src/components/charts.jsx`
* **An RSI pane, drawn only when the series carries a finite `rsi14`** — so a chart fed
  bare bars shows no pane rather than an empty one that reads as a measurement
  (Article 4.2). The price pane gives up exactly the pane's height plus the time axis;
  `height` is unchanged, so no caller's layout moved.
* **Last-price line with its value**, a **hover crosshair** that reads the same row as
  the OHLC strip, and `RSI(14)` + window Δ% in that strip.
* This also repairs a latent emptiness: the component read `ema20/50/200` off bars that
  `/api/candles` never carried, so the overlays drew nothing wherever candles were the
  source. They are now filled from the route that actually returns them.

### Changed — `frontend/src/pages/Overview.jsx`
* **One tile per account, not per paper figure** — the five scopes the matrix below
  already lists (paper, cTrader demo/live, MT5 demo/live) plus `Signals evaluated`, each
  with a provenance chip: `SIMULATED` for the ledger, `BROKER` when a session reported
  money, `NO SESSION` for a demo adapter that is closed, `POLICY` for a live scope. A
  closed or locked scope shows `—` and its state, never a remembered or zero balance.
  The first cut of this row was four *paper* tiles — one of five accounts, repeating the
  four figures the "Paper account" card reports directly below it. The row now speaks
  for all five, and broker money is never summed: two balances are two facts.
* **Market performance & indicator overlay** — 200-bar tail from
  `/api/analysis/indicators`, EMA 20/50/200 + RSI 14, **confirmed swing pivots** drawn
  as `SUPPORT`/`RESISTANCE` (not stops), an EMA-stack verdict derived from the three
  reported values, RSI/ADX/ATR readings, symbol and timeframe selectors from
  `/api/meta`, and zoom that only windows bars the server sent.
* **Market watch** — bid/ask/spread for the seven symbols **while the read-only quote
  feed runs**; otherwise every row reads `NO FEED`, the card explains why, and it links
  to Live Market where the feed is started. Spread is computed in pips from the
  server's own bid and ask. A stored bar close is never printed as a bid.
* **Recent operational activity** — the five newest rows of
  `/api/command-centre/activity` (stage, outcome, symbol, side, broker, account,
  timestamp) with a link to the full log. An outcome this build does not recognise
  renders neutral rather than "failed".
* **System health** — same six verdicts, now two columns beside the activity list.

### Not built, and why
* **"Today's paper P&L"** — `/api/status` reports *week* and *month* realised P&L and no
  daily figure. The tile is **unrealised P&L** (`equity − balance`), which is derivable,
  instead of a "today" number built from a seven-day total.
* **"Active strategies"** — `/api/strategies` is a catalogue of registered strategies
  with parameters and bounds; it has no `active` flag. Engine and account assignment
  live on the fleet and account pages, so no tile invents a count.

### Verified
* `npm run build`.
* Headless Chrome against the deployed bundle (`:8000/app/`) with the deployment key:
  **0 exceptions, 0 console errors, 0 non-2xx responses** on Overview, Market
  Intelligence and Trade Terminal (the three pages that draw `CandlestickChart`); the
  Overview screenshot shows the pane, the pivots and the `NO FEED` watchlist.
* `pytest tests/test_console_shell.py tests/test_console_navigation.py
  tests/test_console_data_provenance.py tests/test_console_live_copy.py` — 28 passed.
* Payloads confirmed against the running API **before** the code was written:
  `series[]` carries `rsi14/ema20/50/200`; `/api/quotes` answers `running:false` with
  `quotes:{}`; `/api/command-centre/activity` returns `stage/outcome/message/created_at`.

---

## [Unreleased] — Console shell: grouped navigation, a jump palette, and honest detail sheets

Three additions to the React console, all of them presentation over endpoints that
already existed. None can widen an authorisation, and that was the test each one
had to pass.

### Added — `frontend/src/components/CommandPalette.jsx`
* **⌘/Ctrl + K jump palette** over `NAV_ITEMS`: the same list the sidebar draws, so
  a page cannot exist in one and be missing from the other. Arrow keys, Home/End,
  Enter, Escape; `role="combobox"` + `role="listbox"` with
  `aria-activedescendant`; focus moves in on open and returns to whatever had it on
  close; the page behind does not scroll.
* **It navigates and nothing else.** It does not import the API layer and has no
  command for place, close, halt, release or connect — a keyboard accelerator that
  changes trading state would be a control surface nobody audited, and every one of
  those actions already lives behind the server's `controls` flags.

### Added — `frontend/src/components/ui.jsx`
* **`Drawer`** — a right-hand detail sheet with the same contract as `Modal` (covers
  the page, says so, traps focus, Escape closes, focus returns to the row that
  opened it, body scroll locked) but it leaves the row in view. One primitive, used
  by Signals, Activity & Audit and the Execution Centre instead of three overlays.
* **`UsageBar`** — utilisation against a server-enforced cap, with
  `role="progressbar"` and `aria-valuetext`. A missing cap or a missing reading is
  drawn as **unknown**, never as an empty bar: 0% is a claim, and the payload did
  not make it (Article 4.2).
* **`StatTile` gained `source`** — a `SERVER`/`POLICY`/`BROKER`/`LEDGER`/`SIMULATED`
  chip that travels with the figure instead of living in a footnote.

### Changed — `frontend/src/App.jsx`
* **Sidebar groups** (`CORE`, `MARKET`, `STRATEGY`, `EXECUTION`, `INFRASTRUCTURE`,
  `CONTROL`, `ANALYTICS`, `SYSTEM`). The desktop sidebar and the phone drawer had
  two copies of the nav markup; both are now `NavLinks`, fed by `groupNavItems()`
  from one `NAV_ITEMS`, so grouping cannot drift between them.
* **Alert count** on the bell and on the Notifications row, from one number: the
  server's own event log, filtered to `warning`/`error`/`critical` (and any failed
  delivery), counted since this browser last opened Notifications. There is no
  server-side read flag and none was invented — the marker is local context and
  the tooltip says so.
* **Jump button** in the header with its ⌘K hint, so the palette is discoverable
  without knowing the shortcut.

### Changed — pages
* **Risk** — the two ad-hoc bars became four `UsageBar`s with provenance: open risk
  vs its ceiling, week realised loss vs the weekly cap, trades today vs the daily
  trade cap (the durable counter the gate reads), and the broker's reconciled daily
  loss vs its cap.
* **Execution Centre** — a **Boundary pipeline** strip (signal → risk gate → ledger
  reservation → broker acknowledgement → position/closure) built from the rows in
  the window; a stage nothing recorded reads `UNKNOWN`/`NONE`, never green. The
  summary tiles carry `LEDGER`/`BROKER`/`GATE`/`RECONCILE` provenance.
* **Signals, Activity & Audit, Execution Centre** — "Full record" opens the row the
  server persisted, including the fields the table has no column for (and, in the
  audit case, the old/new diff). Nothing is reconstructed.

### Fixed
* **Risk read `autotrader.data.risk.panel`, a key the route has never returned.**
  `panel_risk()` answers `daily` and `drawdown` directly, so the "Panel status" line
  could never render and always fell through to nothing. It now shows the worst
  broker drawdown and which broker reported it — or says no session has published
  equity, which is the honest answer.

### Not copied from the reference mockup, deliberately
Fabricated candles and sample economic-calendar rows (an invented market fact), a
paper ticket that lets the browser choose volume (size comes from the risk gate),
the mockup's client-side accounts/engines/kill-switch state (a second authority over
money), and its private design system (this console already has `ui.jsx`).

### Verified
* `npm run build` — 2,236 modules, no errors.
* The **built** console driven in headless Chrome against this deployment:
  all eight group headers render; ⌘K opens the palette listing all 19 pages,
  type-to-filter narrows it, Escape closes it; the bell label reports
  `15 new alerts`; the Risk page renders four labelled progressbars and its
  `POLICY` chips; the Execution Centre renders the boundary pipeline; a lifecycle
  row and an audit row each open the drawer (Escape closes it); **no JavaScript
  errors**.
* `tests/test_console_shell.py` (10 static checks) pins the parts that can go
  quietly wrong: a nav item without a group, a palette that could reach the API,
  a drawer or gauge that is not the shared primitive, and a pipeline that reports
  stages it cannot prove. The existing console tests
  (`test_console_navigation`, `test_console_live_copy`, `test_pwa_assets`,
  `test_console`, `test_console_data_provenance`, `test_console_smoke`) still pass.


## [Unreleased] — AM-4: every account must be registered

**The defect.** The Automated Trading console held a cTrader demo session and
displayed a real balance for an account the operator had never added. The
deployment's `.env` carried `CTRADER_ACCOUNT_ID=49786696`, `CTRADER_IS_DEMO=true`
and an access token, and `POST /api/autotrader/connect` built
`CTraderExecutionAdapter(settings)` from exactly that: so the panel showed
`ctrader · demo · bal 997.86 · eq 997.86` (`****6696`) while the registry row for
that same account had been retired days earlier. `app/execution/engine.py`
`build_adapters` did the same for both brokers. Nothing in the code hard-coded
the account — an audit confirmed that — but nothing required it to be registered
either, which is the same bug wearing a different coat.

**The rule now.** A session exists for a `trading_accounts` row, with that row's
own encrypted credentials, and for nothing else (CONSTITUTION Article 2.6,
amendment AM-4).

### Added — `app/execution/account_sessions.py`
* `resolve(broker, account_id=None)` — the single answer to *whose* adapter is
  built, with stable codes: `ACCOUNT_NOT_REGISTERED` (nothing eligible for this
  broker, and the message says to add one in Settings → Account registry and
  that `.env` is not an account), `ACCOUNT_NOT_EXECUTABLE` (retired, disabled,
  `paper`/`disabled` execution mode, or no stored credentials — the reason is
  named), `ACCOUNT_AMBIGUOUS` (two eligible accounts, none named: the console
  never guesses which funded account to trade), `ACCOUNT_BROKER_MISMATCH` and
  `ACCOUNT_REGISTRY_UNAVAILABLE` (fail closed, never invent a session).
* `registry_report()` — the read-only panel payload: every registered account
  with `eligible` and a stable `reason`, plus a per-broker
  `{registered, eligible, reason}`. It decrypts nothing and opens no session.
* `build_registered_adapters()` and `routed_brokers()` — one implementation of
  which brokers exist and which account each one's adapter belongs to.

### Changed
* `app/engines/factory.py`: the per-account gate is public as
  `build_execution_adapter` (`_execution_adapter` stays as the same-object alias
  the worker and its tests patch), so the console and a supervised engine cannot
  drift apart. A **simulated** cTrader session no longer opens a socket to
  "discover" symbols it already has from configuration.
* `app/execution/engine.py:build_adapters` builds from the registry; a broker
  with no eligible registered account is absent from the mapping instead of
  being built from `.env`.
* `app/api/routes_autotrader.py`: `connect` accepts an optional `account_id`
  (`AutotraderConnectRequest`) and answers the registry's code instead of
  `BROKER_NOT_CONFIGURED`; `/brokers/health` reports `no_registered_account`
  rather than probing a phantom adapter; `GET /api/autotrader` gained
  `registration` and `account_sources`; `controls.connect` is withdrawn when no
  eligible account exists and `control_reasons.connect` says why; a
  `CTRADER_ACCOUNT_ID` in the environment with no registered cTrader account now
  produces a warning that says it will not be traded.
* `app/execution/runtime.py`: the connected engine records which registered
  account each session holds, and a disconnect forgets it.

### Console
* An **account picker** next to Connect (the only thing the request carries is
  `account_id`; there is still no side, price or volume).
* An **Account registry** card listing every registered account with an
  `ELIGIBLE` badge or the exact obstacle, and the registered account named under
  each broker balance.

### Verified
* `pytest tests` — the whole suite, exit 0, no failures. New coverage in
  `tests/test_account_sessions.py` (15 cases) and ten cases across
  `tests/test_autotrader_api.py`, `tests/test_ctrader_api.py` and
  `tests/test_settings_api.py`, including "a deployment with no registered
  account cannot connect", "a `CTRADER_ACCOUNT_ID` in `.env` is never traded",
  "two eligible accounts need a choice", "the session names the account it
  holds", and "a connection test and the cTrader orders handshake need a
  registered account".
* `npm run build` in `frontend/` — 2,235 modules, no errors.
* Read against this deployment's own PostgreSQL: `registry_report()` returned
  `CTRADER DEMO 1` (ctrader, demo, `verification_pending`, credentials present)
  and `MT5 DEMO 1` as `ELIGIBLE`, the retired `CTRADER 1` row absent from the
  listing (soft-deleted), and `GET /api/autotrader` reported
  `registration.available: true` with `controls.connect: true` — where before
  the change the same console showed a `997.86` cTrader session with no
  registered row behind it.


## [Unreleased] — A paper account trades like a demo account, from its own ledger

`execution_mode=paper` used to be a label, not an execution mode: the engine
evaluated the bar, recorded `PAPER_SIGNAL`, and created nothing. There was no
fill, no position, no equity and no stop — the opposite of what a demo account
does, and the reason a "paper account" could not be used to rehearse anything.

### Added — `app/paper/ledger.py`, `app/paper/adapter.py`
* **`PaperExecutionAdapter(BrokerAdapter)`** — the adapter a `paper` account's
  engine is built with, so the existing path (strategy → shared risk gate →
  exposure cap → ledger reservation → submit) is untouched and only the last step
  differs: a simulated fill instead of a socket.
  * fills at the **ask for a buy and the bid for a sell**, from the newest stored
    close ± half of `BACKTEST_SPREAD_PIPS`; a symbol with no candle is refused
    (`NO_MARKET_DATA`) rather than quoted at an invented price;
  * `positions()`, `modify_position()`, `close_position()` and `trade_history()`
    are the ledger's rows, so a stop can be moved and a trade can be closed;
  * a **pending order is refused** (`PENDING_ORDER_UNSUPPORTED`): nothing sweeps a
    resting book, and pretending otherwise would strand the operator's order;
  * `health()` reports `simulated: true`, `state: simulated` and says "no broker is
    contacted", so no console can read it as a broker session.
* **`PaperLedger`** — one row per **trading account** (`paper_accounts
  .trading_account_id`, migration `0021`), created on first use and seeded from
  configuration. Two accounts never share money, and the deployment sandbox
  (`/api/paper/*`, `trading_account_id IS NULL`) can no longer be mistaken for an
  account's ledger — `PaperTradingService.get_account()` is restricted to the
  sandbox rows.
* **Settlement** closes a position when a stored bar takes out its stop or target
  (`STOP_LOSS`/`TAKE_PROFIT`, gap variants included), moves the balance by the
  realised result, and writes a `paper_trades` row with the R multiple. It runs
  before the engine reads the book, so a tick sees what the bars did.
* **The ledger publishes its money** onto the registry row
  (`last_balance`/`last_equity`/`last_snapshot_at`), which is what every console
  page already shows for an account.

### Changed — nothing hardcoded in this path
* `wiring.py` now separates two questions that shared one word: **`BROKER_MODES`**
  (`demo`, `live` — reaches a broker) and **`LEDGER_MODES`** (`paper` — reaches the
  ledger). `EXECUTION_MODES` is what the factory and worker use; `engine_wiring`
  returns both `wires_adapter` and `reaches_broker`.
* `AccountExecutionEngine` takes the account's **mode** instead of stamping
  `mode="demo"` on every ledger row, and defaults its strategy to the registry's
  `DEFAULT_STRATEGY` instead of the literal `"ema_trend"`.
* The factory's paper branch reads market data from `MarketDataService` (there is
  no broker session to read candles from) and money from the ledger, and falls
  back to the account's own `strategy_key`.
* The ledger reads **everything** from configuration or the registry row: starting
  balance (`ACCOUNT_BALANCE`, or a per-account `settings.paper_starting_balance`),
  currency, leverage, symbols, timeframe, spread, commission, contract size and the
  volume grid (`MIN_LOT_SIZE`/`LOT_STEP`/`MAX_LOT_SIZE`). No account id, currency,
  spread or lot size is written in the code.
* `EngineWorker` gained `executes` and `reaches_broker`; `submits_to_broker` now
  means "acts somewhere". The recorded-only outcome became
  `status: recorded` / `code: NO_EXECUTION` — it is the `disabled` case now, not
  paper.
* A paper account's readiness answer is its own (`app/paper/readiness.py`): ready
  means "can fill its ledger", with `broker` reported as *not required* rather than
  missing. The broker readiness reports gate on `reaches_broker`, so a paper
  account still reads not-ready **there** — correctly, because that report asks a
  broker question.
* Console: a paper account shows `Credentials: not required (ledger)`, has no
  Open/Close session buttons (it has no broker session), and no longer raises
  "no stored credentials"; the "routed but no session" item only appears when an
  account is actually meant to trade that broker.

### Verified
* `tests/test_paper_ledger.py` (10), `tests/test_paper_adapter.py` (10),
  `tests/test_paper_engine.py` (3) — identity from the row, specs from settings,
  fill at the ask, target and stop settlement with the balance moving, partial
  close refused, no-candle refused, the sandbox and an account never sharing a row,
  money published to the registry row, and the **whole path end to end**: a worker
  built by the factory fills a position, the same bar is never filled twice, and a
  stop through the market closes the trade.
* `pytest tests` — **1634 passed**, exit 0. The paper suite is 23 tests: 10 for the
  ledger, 10 for the adapter, 3 for the engine end to end.

---

## [Unreleased] — The Broker connections page is ordered by whose thing it is

Reported as "mixed up", with a specific symptom: *a cTrader account was on the page
after every account had been deleted, while an MT5 demo account was being created.*
The cTrader account was real and correct — it comes from `CTRADER_*` in the server
environment, and the page presented it beside the account registry as if it were one.
The page mixed three different subjects in one column, and duplicated two of them.

### Changed — `frontend/src/pages/Brokers.jsx` rewritten
* **Ordered by ownership, not by data source:**
  1. **Accounts — yours** (registry rows and their engines);
  2. **Routing and permission** (what the engine would do with an order);
  3. **Execution adapters** (what each broker reports about itself);
  4. **Deployment transports** — collapsed, and labelled *from the server
     environment*, because they are not accounts.
* **The confusion is answered before it is created.** A two-column band at the top
  states which rows are the operator's and which are the deployment's, and that
  deleting an account does not remove a transport. It also states the count
  ("There are none right now" / "1 registered").
* **A "Needs attention" list, derived from the same facts the page renders**, so an
  item can never point at a problem the page fails to show: engine `ERROR`/`BLOCKED`
  with its `error_state`, missing credentials, `verification_pending`, a routed broker
  with no session, and an unverified feed — each with the button that fixes it
  (Settings → Account registry, Engines, or the transports panel). When nothing is
  wrong the page says that instead.
* **Accounts became cards, one per account**, with the registry status and the engine
  state as *two* facts rather than one chip (a `verified` row is not a live session),
  money that reads "not published" rather than `0.00`, the session line for MT5, and
  four actions: *Open in Engines*, *Credentials & mode*, *Open/Close session*.
* **The routing card now answers "can this broker send right now?"** per broker —
  `routed`, `session`, `permission` — because "permitted" without a session is what
  made the old page promise an order the engine would never send. Live posture keeps
  its blocking reasons.

### Removed
* **`frontend/src/components/Mt5Panel.jsx`** — its account list duplicated the
  registry, its session buttons now live on the account card, and its gateway/bridge
  settings moved to the transports panel. Nothing else imported it.
* The old per-broker "STANDBY" cards (a second copy of connected/balance/equity,
  contradicting the adapter cards an inch above) and the standalone read-only cTrader
  card, which was the thing being mistaken for an account.

### Added — `frontend/src/components/BrokerTransports.jsx`
One disclosure holding the three `.env`-owned connections: the MT5 gateway (with the
exact missing variables as `needs MT5_BRIDGE_URL …`), the cTrader read-only account
session (`Sync account`, `Verify market data`, money fields that say `Unavailable`
instead of zero), and the market-data provider. The summary carries three status
badges so the collapsed state is still informative. Presentational only: the page
polls once and passes state down, so the MT5 permission used by the session buttons
and by the panel cannot disagree.

### Verified
* `frontend`: `vite build` clean; `tests/test_console_smoke.py` renders the built
  bundle in headless Chrome across `overview,risk,engines,accounts,brokers,automation`
  with no uncaught exception (the harness that exists because a blank page once
  shipped while the build said success).
* Rendered against a throwaway database (migrated temp SQLite, `APP_ENV=development`,
  real `.env` transports) in two states — **zero accounts** and **one MT5 demo account
  with `STOPPED` engine** — and screenshotted through CDP at 1500 px. Two defects were
  found that way and fixed before commit: a duplicated JSX fragment that printed
  `) : null}` on the page and stretched an "Add an account" button into a violet slab,
  and a single account leaving a dead column (cards are now full width, six metrics).
  The first screenshot is what showed the original complaint was being answered: with
  zero accounts the page now says so, and the cTrader session sits under *deployment
  transports*, not among the accounts.

---

## [Unreleased] — No fabricated cTrader account id; environment snapshots are pruned

Two audit findings, both about the same habit: a value with no evidence behind it
(Article 4.1 — an adapter reports what it knows, never a plausible-looking value).

### Fixed
* **The simulated cTrader session no longer invents an account.** `app/broker/
  ctrader_execution.py` stamped ``123456`` onto every execution event
  (`ORDER_FILLED`, `ORDER_REPLACED`, `ORDER_CANCELLED`) and fell back to it in
  ``account()`` when nothing was configured, so a stored raw payload attributed a
  fill to an account that does not exist while ``account()`` reported the real id.
  The four literals and the fallback are gone: ``SimulatedCTraderExecutionBackend
  .account_id()`` reads ``CTRADER_ACCOUNT_ID`` and raises
  ``BrokerNotConfigured("CTRADER_ACCOUNT_ID_MISSING")`` when it is not numeric.
  The id is resolved **before** any state changes, so a refusal cannot leave a
  half-applied position. Production builds already supplied the id
  (``overlay_for_account``), so nothing on the money path changes behaviour; a
  dev box with an empty id now says so instead of showing a phantom demo account.
  The transaction-printing path never read the field (``decode_execution_event``
  does not decode it), so no ledger, reconciliation or P&L arithmetic moves.
* **Test-owned snapshots no longer land in the repository's ``backups/``.**
  ``app/deployment/env_file.rewrite_env`` defaulted ``backups_root`` to
  ``DEFAULT_BACKUPS`` **at import time**, so the module attribute
  ``tests/test_mt5_transport_api.py`` monkeypatches had never taken effect; the
  suite had been writing 120-byte ``.env.mt5-transport`` snapshots into the real
  backups directory (20 of them, 2026-12-06 → 12-07). The default is now resolved
  at call time; the two suites were re-run and created no new directory.
* **Backups are written ``0600``.** ``rewrite_env`` copies the environment file
  before rewriting it; the copy is exactly as secret as the original and must not
  be subject to a permissive umask (the pruned snapshots were ``0644``/``0664``).

### Added
* **`scripts/prune_env_backups.py`** — the retention side of the same problem.
  Every env rewrite leaves a full copy (broker tokens, client secret, the
  credential encryption key, the API key) under ``backups/``; the hand-made
  ``.env.<topic>.bak`` files of earlier phases were worse. ``--check`` is the
  default and destroys nothing (exit 1 when plaintext snapshots exist, so a cron
  job can tell "work to do" from "clean"); ``--apply`` keeps the newest ``--keep``
  (default 2) and shreds the rest with ``shred --remove --zero`` (falling back to
  an unlink, and saying so); ``--all`` shreds every snapshot.
  * **The last copy of a secret is never destroyed**: a snapshot naming a
    credential key that ``--require-in`` (default ``./.env``) does not have is
    retained and reported, and a missing reference file means nothing
    credential-bearing is shredded.
  * Only regular ``.env*`` files inside the backups root are candidates — a
    database dump, the live ``.env`` and any path resolving outside the root are
    never touched — and a directory emptied by shredding is removed.
  * No value is ever printed: the report carries paths, sizes, modes and
    credential **key names** only.
* **`scripts/healthcheck.sh` carries the finding.** The operator's existing entry
  point runs the same check **first**, before it touches the network, so an API
  outage cannot mask a credential copy on disk, and it prints beside the kill
  switch and the live posture: `secrets: OK (2 snapshot(s) … 0 pending prune)` or
  `secrets: REVIEW (run … --apply)`. A pending finding contributes to the script's
  exit `1` (degraded), which means a monitoring loop that already calls the health
  check covers this without systemd. The summary is parsed from `--json`
  (`found` / `selected` / `kept`) rather than guessed from the exit code, because
  "nothing to prune" and "nothing exists" are different facts — a probe with one
  snapshot exposed the first wording ("OK (no plaintext snapshot)") as wrong.
* **`docs/OPERATIONS_RUNBOOK.md § 5`** documents the snapshots, the retention
  window and the three invocations.
* **`deploy/systemd/mtaagrid-env-prune.{service,timer}`** — the schedule. Mondays
  03:30, `Persistent=true`, running `--check` **only** and hardened
  (`ProtectSystem=strict`, `ReadOnlyPaths=/opt/mtaagrid/backups`): a schedule may
  report, it may not shred. Exit `1` marks the unit failed and the journal names
  paths and credential key names; the harden makes a wrong edit to the unit still
  unable to delete a snapshot. The journal is therefore safe to keep and read.

### Changed
* **The live account number is out of the whole history, not just the code.**
  `tests/test_declare_live_transport.py` had used it as a fixture; the working tree
  was fixed earlier, and the history is now rewritten (`git filter-repo
  --replace-text`, value → `99000123`) across **all** refs, including the 112 local
  `refs/cline/checkpoints/*`. A pre-rewrite bundle (`backups/pre-rewrite-*.bundle`,
  git-ignored) keeps the old objects recoverable on this host; the rewritten `main`
  was pushed with `--force-with-lease` pinned to the exact sha the server held.
  Verified by a **fresh mirror clone of GitHub**: no occurrence in any blob or
  commit message; locally, reflogs expired and `git gc --prune=now` leaves 0
  unreachable objects. No `.env` was ever tracked (only `.env.example`), so the
  tokens were never in the object database.
  * GitHub may retain unreachable objects for a period after a force-push, and any
  *fork or existing clone* still holds the old commit. Purging the former needs a
  GitHub Support request; the latter is outside this repository.
* **The retention window is reported, not implied.** `--check` exits `1` only when
  snapshots exist *outside* `--keep` — so "nothing to prune" and "nothing exists"
  are told apart by `--json` (`found` / `selected` / `kept`) instead of by an exit
  code that cannot express both.
* The real account number is out of the test suite (fixture `99000123`), and every
  helper that opens a simulated cTrader session declares an account, because the
  session refuses to guess one.

### Verified
* `scripts/prune_env_backups.py --check` on this repository: 22 snapshots, 12
  credential key names each, nothing removed, exit 1.
* `--apply --keep 2`: 20 shredded (including the five hand-made ``.bak`` files and
  the drill's ``.env``), 2 kept; `--all --apply`: the remaining 4 shredded,
  0 left, 14 emptied directories removed. `backups/` now holds the database
  backup and no environment copy; a re-check exits 0 with "nothing to prune".
* A repository-wide search for the live account number now finds it in the live
  ``.env`` only (it is not repeated here) — in the working tree, in every local
  ref, and in a fresh mirror clone of GitHub.
* `scripts/healthcheck.sh` against a dead port, with snapshots staged: `secrets:
  OK (2 snapshot(s) … 0 pending prune)` when everything is inside the retention
  window, and `secrets: REVIEW` + the pending paths with exit `1` when two are
  outside it; the probes were then shredded by the tool itself (0 left, and the
  health check returns to `secrets: OK (0 snapshot(s) …)`).
* `systemd-analyze calendar` confirms the timer elapses Mondays 03:30 EAT;
  `systemd-analyze verify` parses both units (its only complaint is the production
  `/opt` path absent on this host). `sudo` here needs interactive authentication
  and `/opt/mtaagrid` does not exist, so `systemctl enable` is the one step that
  must run on the VPS.
* Ten new tests in `tests/test_prune_env_backups.py` (check destroys nothing and
  prints no value, apply keeps the newest, ``--all``, wide keep window, missing
  directory, JSON carries key names only, root containment, last-copy retention,
  absent reference file, emptied directory removed) and two in
  `tests/test_execution.py` (a session with no id refuses and leaves no position;
  every simulated event carries the configured id, with the adapter reporting
  ``****0123``).
* `pytest tests` — **1607 passed**, exit 0. This change adds 12 tests (2 in
  `tests/test_execution.py`, 10 in `tests/test_prune_env_backups.py`).

---

## [Unreleased] — The MT5 transport can be changed from the console (admin only)

Decision **B** from the transport discussion, implemented: a host-level switch,
not a per-account one. `Settings → MT5 transport` reads `MT5_BRIDGE_URL` /
`MT5_BRIDGE_TOKEN` and can change them — as a **process** setting, so the answer is
always `restart_required`, and nothing pretends otherwise.

### Added
* **`app/deployment/env_file.py`** — the one env-file writer in the repository:
  parse, writability check, timestamped backup, write-then-`os.replace`, mode
  `0600`, "unchanged means no write". `scripts/declare_live_transport.py` now
  delegates to it, so a change from a shell and a change from the console cannot
  diverge.
* **`app/deployment/mt5_transport.py`** — validation and the decision:
  * URL must be `http(s)` with a host, no credentials/query/fragment; plain `http`
    only to loopback or a private address (a bearer token on the public wire is
    refused);
  * token ≥ 16 characters; a URL without a token is half a transport;
  * setting a URL also writes `MT5_SIMULATED=false` — otherwise the legacy adapter
    would keep using the simulator while the console claimed a gateway;
  * `clear` removes the transport and says every MT5 session will refuse with
    `MT5_GATEWAY_NOT_CONFIGURED` until one is set again.
* **`GET`/`POST /api/deployment/mt5-transport`** — posture and change:
  * `GET` reports **in effect** vs **in file** and `restart_pending`, the env file
    path and whether this process can write it, plus a token **fingerprint**;
  * `POST` defaults to a **check** (`apply: false`) that writes nothing; `apply:
    true` writes with a backup and returns `restart_required: true`;
  * **admin only**: the API key counts as admin; a user token needs the `admin`
    role. An `operator` is refused with `ADMIN_REQUIRED` — the transport decides
    the endpoint every order is sent to;
  * audited both ways (`settings_audit`, `source: deployment-api`), including
    refusals, with no token in the row.
* **`DEPLOYMENT_ENV_FILE`** setting (default `.env`) naming the file a restart
  actually reads.
* **`Settings → MT5 transport`** console tab: effective vs file, restart-pending
  badge, check/apply/clear, blockers and notes, backup path, and — when the file is
  not writable (the production compose is `read_only: true` with the env injected)
  — the handler says so and shows the host CLI instead of a dead button.
* The account card no longer claims "Read through the Windows gateway": it names
  `MT5_BRIDGE_URL` and leaves the implementation to the deployment (Article 4).

### Verified
* `tests/test_mt5_transport_api.py` (18): posture without the token and with
  `restart_pending`; check writes nothing; apply writes URL/token/`MT5_SIMULATED`
  with a timestamped backup and mode `0600`; idempotent re-apply; `clear`; seven
  refusal cases each leaving the file byte-identical; an unwritable path refused
  with its reason; operator → `ADMIN_REQUIRED`; viewer → refused by the
  middleware; admin and API key allowed; the audit row carries no token.
* `tests/test_declare_live_transport.py` still green against the shared writer.
* `tests/test_deployment.py` — the old invariant ("the deployment API has no
  controls") became "exactly one route writes, and it is the transport switch".
  The assertion changed with the decision, not around it; readiness and info stay
  read-only, and a second writing route now has to be deliberate.
* Frontend build green (`vite build`), with the new tab wired to working endpoints.
* `python -m pytest tests` — 1,595 tests, exit 0.
* On this deployment: `GET /api/deployment/mt5-transport` returns
  `transport: unconfigured`, `env_file: .env`, `writable: true`, no token, and
  `restart_pending: false` — the honest state, since no bridge is configured here.

### Not done, on purpose
* **No hot switch.** Mutating the running `Settings` was rejected: clients cache
  base URLs, a mid-flight change splits the fleet, and a restart would silently
  revert it — the worst of the three.
* **No per-account transport** (decision D3 stays deferred): one URL, deployment-wide.
* **Nothing here can enable live trading.** It changes where an order would go, not
  whether one may exist.

---

## [Unreleased] — The provider MT5 bridge: implemented against a sealed provider seam

The third MT5 transport from `docs/MT5_PROVIDER_PLAN.md` now exists as code, with
all six decisions taken as recommended. It implements **the same HTTP contract** as
the Windows gateway, so the application, its engines and its verifier are
unchanged: switching transport is a change of `MT5_BRIDGE_URL`.

### Added
* **`bridge/mt5_provider/`** — the service:
  * `settings.py`: token required at start-up (16+ chars), `MT5_PROVIDER_ALLOW_LIVE`
    default **false**, and a combination that is **refused**: `ALLOW_LIVE=true`
    while `SIMULATED=true`. A simulator cannot carry real money, so it may not
    look like it can.
  * `provider.py`: the `ProviderClient` protocol plus `SimulatedProvider` — a
    deterministic contract exerciser (fixed quotes, arithmetic fills, closed bars
    only, `None` for an unpublished commission). No network, no credentials.
  * `service.py`: the gateway semantics — identity fixed per session, environment
    verified **in both directions and on every read**, the **two-key** live rule,
    volume/step/stop/pending validation from the provider's own specs,
    idempotency by `client_order_id`, `ORDER_OUTCOME_UNKNOWN` on a submit timeout,
    and a TTL reaper.
  * `app.py`: the contract surface (`/livez`, `/health`, `/accounts/...` including
    order/modify/close/cancel/reconcile/order_result), bearer auth in constant
    time, 401 for anonymous callers, no OpenAPI, `{code, detail}` refusals.
* **`deploy/systemd/mtaagrid-mt5-provider.service`** and
  **`bridge/.env.provider.example`** — unprivileged, loopback, no durable state.
* **`docs/MT5_PROVIDER.md`** — what runs, what `GET /health` discloses, what a real
  vendor client must implement, and the limitations.

### The six decisions, as built
| | Decision | How it appears in the code |
| --- | --- | --- |
| D1 | custody accepted with controls | `MT5_PROVIDER_CUSTODY` is reported by `/health`; the simulator states it holds nothing |
| D2 | provider **bridge**, not in-app backend | a separate service; the app is untouched (R12 test) |
| D3 | no mixed fleets in v1 | one `MT5_BRIDGE_URL`; documented as a limitation, not half-built |
| D4 | provider region nearest the broker | operator setting; the service is region-agnostic |
| D5 | custody disclosed, not implied | `transport`, `provider`, `custody`, `simulated` in `/health`; the verifier prints them |
| D6 | outage stops, never retries | `ProviderError` → error status; a submit timeout is `ORDER_OUTCOME_UNKNOWN` |

### Fixed — a defect the contract harness found
* **Every pending MT5 order read as "none".** `MT5AccountAdapter.pending_orders()`
  read `price`/`volume`, while the gateway publishes
  `price_open`/`volume_current`; the parser now accepts both. An empty list is the
  one answer that cannot be told apart from "there are no orders"
  (`test_pending_orders_parse_the_gateway_shape_as_well_as_the_legacy_one`).
* The provider bridge's `orders()` now mirrors the gateway shape exactly
  (`type` as a word, `type_code` as the number, `side` as a word), which is what
  made the mismatch visible.

### Refined — the verifier, without weakening it
`scripts/verify_mt5_gateway.py` now accepts the provider bridge's service name,
and its `--require-terminal` check is satisfied by `transport_available` when a
provider is answering. Against the **simulator** the detail reads
“a provider transport is reachable (SIMULATED — not a broker)”, so a simulated
bridge is never presented as a broker. `/health` also gained `transport`,
`provider`, `custody` and `simulated` in the report.

### Verified
* `tests/test_mt5_provider_service.py` (25): the money rules — environment both
  ways, two keys, validation, idempotency, unknown outcome, outage, history nulls,
  custody disclosure.
* `tests/test_mt5_provider_contract.py` (8): the **application's own**
  `MT5GatewayClient` + `MT5AccountAdapter` against a live provider bridge on a
  socket — connect, specs, quotes, candles, market order, replay, modify, close,
  pending order, cancel, history, and `probe()` READY.
* `tests/test_mt5_account_adapter.py` +1 regression for the pending-order shapes.
* `python -m pytest tests` — 1,577 tests, exit 0.
* End-to-end on Linux: the service ran from `bridge/.env.provider.example`, and
  `scripts/verify_mt5_gateway.py --require-terminal` returned
  `READY` with `livez: HTTP 200 (mt5-provider)`,
  `auth_required: HTTP 401 without a token`, and
  `terminal: a provider transport is reachable (SIMULATED — not a broker)`.

### Not verified, and stated as such
* **No vendor client is integrated.** With `MT5_PROVIDER_SIMULATED=false` and no
  client, the service refuses to start; there is no silent fallback to the
  simulator.
* No real demo account has traded through this transport, so Article 4.5 is not
  satisfied for a vendor — the harness proves the contract, not a broker.

### Rollback
Point `MT5_BRIDGE_URL` back at the Windows gateway, or stop the service. No
migration, no schema change, no durable state, no credential at rest.

---

## [Unreleased] — Scoped, not built: a third-party managed MT5 provider transport

**Nothing in this entry is implemented.** It records a scope, the decisions it
needs from the operator, and the tests that would have to exist before a line of
it could touch money. The document is `docs/MT5_PROVIDER_PLAN.md`.

### What was scoped
A third MT5 transport: a provider-hosted terminal (MetaApi-class) reached over
HTTPS/WebSocket, instead of a Windows gateway you operate. The plan establishes
that the application already defines the whole contract
(`app/broker/mt5_gateway.py`), so the adapter is a **drop-in `MT5_BRIDGE_URL`**
and the app, its ten-condition conjunction, its per-account authorisation, its
ledger and `scripts/verify_mt5_gateway.py` stay unchanged.

### The five things the scope pins down
* **Shape A over B.** A provider-facing bridge (new service implementing the
  existing HTTP contract) rather than an in-app backend: the money path is
  untouched, and the same verifier proves it. Shape B is rejected for phase 1.
* **Custody is a decision, not a detail (D1).** A provider necessarily stores the
  MT5 password; today no third party does. `docs/SECURITY_MODEL.md` must name the
  sub-processor and the controls, or the plan stops.
* **Twelve hard requirements (R1–R12)**, each mapped to an existing rule and a
  test. R1 — an explicit, trustworthy demo/live classification — is the viability
  gate: without it the environment cannot be verified and Article 4.4 forbids
  pretending otherwise.
* **Six decisions (D1–D6)**, including mixed fleets, which would require
  threading the already-stored-but-unused `broker_connections.gateway_url` into
  the factory — a money-path change, hence a separate decision.
* **Kill criteria and a vendor questionnaire.** No idempotency key, no symbol
  specifications, or a vague environment answer ends the project; the Windows
  gateway stays.

### Phases and estimate
P0 vendor spike (1–2 d, outside this repo) → P1 contract fake + harness (3–5 d) →
P2 provider bridge (5–8 d) → P3 demo evidence (3–5 d) → P4 live enablement
(2–3 d). **3–4 weeks** of one developer's focused time; nothing touches money
before P4.

### Not verified, and stated as such
No provider account was created, no vendor API was contacted, and no provider
specifics are asserted in the plan — vendor selection is P0 precisely because
those answers are unknown.

---

## [Unreleased] — A managed cloud bridge for MT5, with no new credential custody

**What this is.** The gateway in `bridge/mt5_bridge/` can now be provisioned and
proven on a cloud Windows instance you control. The Ubuntu application is
unchanged (it still speaks `MT5_BRIDGE_URL` + bearer token), and **no third party
ever holds an MT5 password**: the gateway keeps one child process per account and
stores no credential at rest.

**What this is not.** A Linux/Wine container dressed up as a supported transport.
`MetaTrader5` is Windows-only; Wine is unverified, unsupported by MetaQuotes, and
shipping it as supported would break Article 4.4/4.5. The runbook says so in its
first section and offers the verifier for anyone who wants to experiment.

### Added
* **`bridge/mt5_bridge/provision.py`** — the decisions an installer must not get
  wrong, in Python and unit-tested on Linux:
  * a 48-character bearer token is generated, and the **report never carries it**
    (`--json` includes only its length and a 12-character fingerprint);
  * `MT5_BRIDGE_ALLOW_LIVE=true` is written only with **both** `--allow-live` and
    `--confirm-live` (`LIVE_CONFIRMATION_REQUIRED` otherwise);
  * `--apply` is idempotent: an existing token is reused unless `--rotate-token`,
    written `0600` where POSIX modes exist, write-then-replace so a crash cannot
    leave a half-secret;
  * `MT5_TERMINAL_PATH` must live under `MT5_BRIDGE_TERMINAL_ROOT`; the symbol
    suffix must include its separator; a non-loopback bind without a declared TLS
    proxy (or an empty server allow-list) is called out in `notes`;
  * account credentials are deliberately **not** written: a cloud gateway is
    multi-account and the secrets stay in the Ubuntu registry.
* **`scripts/verify_mt5_gateway.py`** — read-only remote verification of a bridge
  from the Ubuntu host: `transport` (TLS or loopback), `livez`, **`auth_required`
  (an order surface must answer 401 without a token)**, `health`, `sessions`, and
  optional `terminal`. Exit `0` ready · `1` a check failed · `2` not configured;
  it prints no token and starts no session.
* **`deploy/cloud-bridge/`** — `README.md` (instance sizing, network rules first,
  the terminal's interactive-session requirement, Caddy/tunnel TLS, provisioning,
  logon task, token rotation, upgrades, rollback, what is and is not verified) and
  `provision.ps1`, a `-WhatIf`-capable wrapper that delegates every security
  decision to the provisioner and only does Windows plumbing (venv, `icacls`,
  firewall limited to the Ubuntu IP, `schtasks`).
* `docs/MT5_BRIDGE.md` — a "Hosting the bridge in the cloud" section pointing at
  the runbook.

### Fixed during this work
* **The report described a token that was never written.** On the generating
  path, `plan()` and `render_env()` each resolved an empty token, so the printed
  fingerprint belonged to a different secret than the file contained. Found by
  running the CLI end-to-end, fixed by resolving once in `write_env`, and pinned
  by `test_the_written_file_matches_the_token_the_report_described`.
* A wildcard bind (`0.0.0.0`) produced `http://0.0.0.0:8765` as the client URL —
  not a dialable address. It now yields a `<bridge-host>` placeholder with a note,
  and `test_a_wildcard_bind_does_not_become_a_client_url` holds it.

### Verified
* `tests/test_mt5_bridge_provision.py` (20): token generation and non-disclosure,
  the two-key live switch, idempotent reuse and explicit rotation, `0600`, dry
  run, terminal-root and suffix validation, the wildcard-bind placeholder, the
  CLI's check/apply/refuse paths — and the rendered file loaded back through the
  **real** `BridgeSettings`, so an env-var typo fails on Linux rather than on the
  cloud host.
* `tests/test_verify_mt5_gateway.py` (9): the **real** bridge app served on a
  loopback socket, the wrong-token path (`UNAUTHORIZED`), `--require-terminal`
  (`TERMINAL_UNAVAILABLE`), `--expect-tls` (`TLS_REQUIRED`), an unreachable host,
  the unconfigured case (exit 2), and a deliberately unauthenticated app caught as
  `BRIDGE_UNAUTHENTICATED`.
* On this deployment: `scripts/verify_mt5_gateway.py` reports
  `MT5_GATEWAY_NOT_CONFIGURED` and exits 2 — which is the truth, since no gateway
  is configured here.
* `python -m pytest tests` — 1,543 tests, exit 0.
* End-to-end on Linux: the bridge served a generated `.env.bridge` on a loopback
  socket; the verifier returned `READY` (`auth_required: HTTP 401 without a
  token`), and `--require-terminal` returned `NOT READY (TERMINAL_UNAVAILABLE)` on
  a host without `MetaTrader5` — the same answer a freshly provisioned cloud VM
  gives before the terminal is installed.

### Not verified, and stated as such
* No cloud VM was created for this work, and `provision.ps1` has not been run on
  Windows in CI. The README marks §1–§6 as the authoritative path and the wrapper
  as convenience; each step ends in a check the operator can see.
* A real MT5 login through a cloud gateway remains the Article 4.5 evidence step
  (`scripts/verify_mt5_account.py --account <uuid>` against a demo account).

### Rollback
Revert this commit series. Nothing here is a migration, a schema change or a
change to the money path: the provisioner writes a config file that did not exist
before, and the verifier only issues GETs.

---

## [Unreleased] — AM-3: the engine factory wires **live**, and readiness can no longer pretend

**The defect.** AM-1/AM-2 made live trading *representable* and every adapter
environment-aware, but the per-account engine factory still carried
``if mode == "demo"``. A live account could therefore satisfy all ten Article 1
conditions, report ``ready: true``, start an engine — and record every signal
instead of placing an order, because no adapter had been built for it. Verified
before the fix with a probe of ``build_worker``:

```
MODE live worker.mode live adapter None execution None submits False
```

The tests that were supposed to catch it asserted
``worker("live").submits_to_broker is True`` with an adapter injected **by hand**
(`tests/test_live_enablement.py`), which cannot see the factory.

### Fixed
* **`app/engines/wiring.py` (new).** One list — ``BROKER_MODES = ("demo",
  "live")`` — and one report, :func:`engine_wiring`, read by the engine factory,
  the worker and both readiness reports. ``paper`` and ``disabled`` are not in
  it: they never submit, and the readiness report now says so instead of showing
  every broker gate green.
* **`app/engines/factory.py` — `build_worker`** builds the per-account adapter and
  the execution engine for ``demo`` **and** ``live``. The refusal for a live
  account (`LIVE_ACCOUNT_LOCKED` from the conjunction,
  `LIVE_ACCOUNT_NOT_AUTHORISED` from the account record) is raised by
  `_execution_adapter`; the factory now reaches that gate instead of skipping it.
* **`app/engines/worker.py` — `submits_to_broker`** reads the same tuple, so the
  factory and the worker cannot drift apart again.
* **Readiness reports gained an `engine_wiring` gate** (`app/broker/
  ctrader_account_execution.py`, `app/broker/mt5_account.py`). A paper account is
  no longer reported ``ready`` — it cannot place an order, and the gate names the
  mode. The console renders gates generically, so no frontend change was needed.
* **Stale copy removed.** The cTrader readiness note said “this build never
  activates live trading”, which AM-1 made false (Article 4 in both directions).
* **MT5 gateway gap is named, not generic.** `MT5GatewayClient.__init__` now
  raises `MT5_GATEWAY_NOT_CONFIGURED` (the code the session service and
  verification already used) instead of a bare `BROKER_NOT_CONFIGURED`, so an
  engine start, a console read and the runbook agree. `GET /api/mt5/status` gained
  `blocking` (the settings this host is missing, in fix order), `gateway_probe`
  (the next check once they are set — the route does no network I/O, so it never
  claims "reachable") and `live_windows_requirements` (the Windows-host switch and
  allow-list a live session additionally needs).
* **`AuthService.set_role` + `scripts/create_user.py --role` on an existing user.**
  A self-registered `intagemax@gmail.com` joins as ``viewer`` and could not write
  anything, with no in-place fix. Promotion now exists, revokes that user's
  sessions, and the CLI refuses to recreate an existing user by accident. A role
  still cannot enable live trading (Article 1).

### Added — proof
* `tests/test_engine_factory.py` (9): a live engine is wired and would submit; a
  demo engine still is; paper/disabled never are; a live engine in a test process
  is refused with `LIVE_ACCOUNT_LOCKED`; a live engine without the account
  authorisation is refused with `LIVE_ACCOUNT_NOT_AUTHORISED`; the readiness
  report and the factory agree, including the paper case.
* `tests/test_mt5_api.py` — the status route names `MT5_BRIDGE_URL`,
  `MT5_BRIDGE_TOKEN` and the Windows-side `MT5_BRIDGE_ALLOW_LIVE`.
* `tests/test_auth_service.py` — promotion revokes the token that carries the old
  role; an unknown role is refused and changes nothing.

### Verified
* Six modules, 98 tests green (engine factory, cTrader per-account execution, MT5
  adapter, live enablement, MT5 API, auth service).
* `python -m pytest tests` — 1,514 tests, exit 0.
* `app/engines/factory.py` probe after the fix (the test asserts it): a live-mode
  account yields `adapter` ≠ None, `execution` ≠ None, `submits_to_broker True`.
* Live deployment read: `GET /api/accounts/{id}/readiness` now names
  `engine_wiring: ok` for a demo account and the real blockers separately
  (`credentials` missing, `gateway` unset); `GET /api/mt5/status` returns
  `blocking = ["MT5_BRIDGE_URL …", "MT5_BRIDGE_TOKEN …"]` on this host.
* `scripts/create_user.py --list` on the deployment: the operator account exists
  with role `admin`; promotion (`--role`) and its session revocation are covered by
  `tests/test_auth_service.py`.

### Unchanged on purpose
* The ten-condition conjunction (`Settings.live_trading_permitted`) is untouched
  and still the only implementation; a live engine refuses without it.
* No HTTP order route, no funding path, no CLI execution. Orders are still placed
  only inside a per-account engine through the risk gate, the idempotency ledger
  and the durable kill switch.
* A role remains a configuration authority, never a money authority: a promoted
  user still cannot arm live trading.

### Rollback
Revert this commit series. Nothing here is a migration or a schema change; the
revert restores the demo-only factory branch, which is fail-closed (a live
account records signals) rather than unsafe.

---

## [Unreleased] — Console data provenance, and engine scope enforcement

Every console surface was audited for the two ways it could stop showing the
account holder's data: reading a figure from the browser, or inventing one. **No
data page renders mock, fixture, browser-local or hard-coded account figures.**
Balances, positions, engines, executions and performance come from `/api/...`;
browser storage holds only the credentials (`lib/api.js`), the device label
(`LoginDialog.jsx`) and the selected account tab (`Accounts.jsx`). The public lock
screen and the calendar carry no account data; the calendar says so and shows no
invented rows.

The audit also found and fixed a real isolation gap. `AccountService` filters
`TradingAccount.owner_scope`; `EngineService` did not, so `list()`, `get()`,
`for_account()` and every control method could reach an engine in another owner
scope on a shared database. Engine reads and controls now resolve through a
scoped helper; `release` stays silent for another scope's row. This does **not**
add per-user isolation: `docs/AUTH.md` §7 still applies — a user sees every
account in the deployment `owner_scope`, and there is no per-account ACL.

### Fixed
* `Automation` rendered a false `$0.00` when the paper balance was absent; the
  formatter's em dash is now used, matching the rest of the console.
* The public lock screen claimed "live trading locked" on a deployment that is
  live-authorised; the copy is now "gated" and the stale-claim guard covers it.

### Verified
* `tests/test_console_data_provenance.py` (5) and
  `tests/test_console_live_copy.py` (7).
* 181 targeted engine, account, command-centre and autotrader tests, including a
  new cross-tenant engine regression; frontend build green.
* Live: `/api/accounts` 2 = database 2; `/api/paper/account` 5000.0 = database
  5000.0; `/api/engines` 2 = database 2.

---

## [Unreleased] — The safety strip quotes the server, not a retired capability

`SafetyPanel` no longer says *“This build does not support live execution and the
adapters refuse a live account.”* That sentence was true before AM-1/AM-2 and
false after them. The live banner now renders `/api/status.live_trading.notice`,
which names the remaining conditions (the account's own recorded authorisation
and a released kill switch) instead of denying a capability the platform has.

`tests/test_console_live_copy.py` now lists both retired sentences in
`STALE_CLAIMS`, and a new check pins the banner to `live?.notice`, so the copy
cannot drift from the server again. `docs/SECURITY_MODEL.md` and
`docs/EXECUTION.md` were corrected to the AM-1 conjunction and the two-host MT5
rule (`MT5_BRIDGE_ALLOW_LIVE`).

### Verified
* `tests/test_console_live_copy.py` (7 cases) and the frontend build.

---

## [Unreleased] — Forgot password / forgot email, through the linked Telegram chat

Recovery now works without an email provider: the **linked Telegram chat** is the
verified channel. `password/forgot` sends a reset code, `password/reset` changes
the password and revokes every session, and `email/recover` sends the registered
address to the chat linked to a phone number. All three give **uniform** answers,
so they cannot be used to discover which accounts exist.

### Added
* `POST /api/auth/password/forgot`, `/api/auth/password/reset`,
  `/api/auth/email/recover` (public, but rate-limited and enumeration-safe).
* Purpose-scoped `password_reset` codes (cannot be used as login/registration).
* `password_reset_available` in `/api/auth/status`.
* Console: **Forgot password?** and **Forgot email?** in the sign-in dialog, with
  a reset-code + new-password step and a phone-based email recovery step.

### Verified
* `tests/test_auth_recovery.py` (8 cases): full reset flow (old password refused,
  new password + login code accepted), uniform unknown-address/number answers,
  wrong code, a short password not consuming the code, email delivery to the
  linked chat, `RECOVERY_UNAVAILABLE` without a bot token, and the HTTP flow.
* Live: posture `password_reset_available: true`; unknown email/phone → generic
  `200`; a bad reset code → `400 VERIFICATION_INVALID`; the lock-screen dialog
  renders both “Forgot …?” links.

---

## [Unreleased] — The console is a public lock screen until you sign in

`/app` now renders a full-screen **public page** (what the platform is, plus
**Sign in**, **Create account** and **Use an API key**) whenever the browser holds
no credential. The console shell and its data pages do not mount behind it, and
`/api/status` / `/api/meta` are not polled while locked, so a signed-out tab no
longer produces 401 noise. `/` already redirects to `/app/`, so this is the front
door. It is presentation only: the API still enforces every rule, and nothing on
the lock screen can trade.

### Added
* `frontend/src/components/LockScreen.jsx` — the public landing/lock page.
* `App.jsx` gates the shell behind `if (locked)`; the protected queries run with
  `enabled: !locked`.
* `LoginDialog` accepts `initialMode` and `onClose`, so the lock screen can open
  the sign-in or create-account form, and closing it returns to the public page.

### Verified
* Headless Chrome against the live server: the DOM shows `LOCKED`,
  “Automated FX trading”, `Sign in`, `Create an account`, `Use an API key`, and
  the console nav (Command Centre, Engine Fleet, …) is **absent**.
* `tests/test_console_auth.py` asserts the lock gate and the disabled polling.

---

## [Unreleased] — Telegram is the second factor on every login, and linking is in the UI

Human login is now **password + a Telegram one-time code**, not password alone.
Sign-up links Telegram from the console with a **deep link and auto-detection**;
no numeric chat id is typed. The deployment API key is unchanged: it remains the
machine/bootstrap path and the way in while an account is still unlinked.

### Added
* `AUTH_TELEGRAM_LOGIN_REQUIRED` (false) and `TELEGRAM_LINK_TOKEN_TTL_SECONDS`
  (900). The flag requires verification and a bot token; it is read directly so a
  removed token fails **closed** (no tokens issued) rather than open.
* `POST /api/auth/login/verify` — consumes the login code and issues the pair.
* `POST /api/auth/telegram/link/start` — re-checks the password and returns a
  single-use `https://t.me/<auth bot>?start=<token>` deep link.
* `GET /api/auth/telegram/link/status?token=…` — reads `getUpdates`, matches the
  `/start <token>`, asks the chat to **share its phone number** with a
  reply-keyboard button, and on the contact update binds `telegram_chat_id` **and**
  `telegram_phone`, then sends the next code (registration for an unverified
  account, login for a verified one). The status reports `stage: start|phone` and
  the number is returned only masked.
* `telegram_phone` on `users` (migration `0019`, additive) and
  `telegram_phone_masked` in every user description. A forwarded contact card is
  ignored: `contact.user_id` must equal the sender id, so only the person's own
  verified number is accepted.
* **Sign-up requires `phone`** (migration `0020`): `POST /api/auth/register`
  without it is `422`. The Telegram-shared number is compared with it — an
  unverified account is **corrected** (`phone_corrected: true`), a verified one is
  refused (`PHONE_MISMATCH`). `phone`/`telegram_phone` are masked and
  `phone_verified` reports a match.
* `POST /api/auth/register` without a chat id now returns a `link` object instead
  of `TELEGRAM_REQUIRED`; the numeric-id path is kept for CLI/older clients.
* `TelegramSettings.auth_bot_username()` and a stored
  `verification_bot_username`, so the deep link needs no per-request `getMe`.
* Console: the dialog is four steps — sign in, create account, **link Telegram**
  (Open Telegram + polling), enter the code. `login` returns a challenge; the
  dialog verifies it and only then holds a token.
* `getUpdates` is read *only* to complete a link; it cannot place, close or resize
  an order and has no command path.

### Verified
* `tests/test_auth_telegram_login.py` (9 cases): login is a challenge not tokens;
  `verify_login` issues the pair; a wrong code is refused; an unlinked account
  gets `TELEGRAM_NOT_LINKED`; the register → link → verify → login flow; polling
  before Start; `start_link` re-checks the password; the same flow over HTTP.
* Live: posture reports `telegram_login_required: true`; admin password login
  returns `403 TELEGRAM_NOT_LINKED`; link start returns the @mtaautoauthbot deep
  link; the API key still returns `200` on a protected route.
* Full suite re-run after pinning the new flag in `tests/conftest.py`.

---

## [Unreleased] — Telegram settings in the console

The Telegram channel can now be configured from **Settings → Telegram** instead of
editing `.env`. The bot token is a credential, so it is stored like one: encrypted
at rest, never returned, validated before it is saved and redacted in the audit
row. Nothing on the panel can trade.

### Added
* `app/telegram/client.py` — minimal outbound Bot API (`getMe`, `sendMessage`);
  no webhook, no polling, no command path.
* `app/telegram/settings.py` — load/save/apply/reset the channel. The token is
  stored under its own `app_settings` key as `mgc1:…` (Fernet via
  `CredentialCipher`), masked on read (`****abcd`), validated with `getMe` before
  it is written, and fails closed (`CREDENTIAL_KEY_MISSING`) without a key. It is
  applied to the live `Settings` at boot and on save, so the notifier and the
  account-verification code sender pick it up without a restart.
* `GET/PUT/DELETE /api/telegram` and `POST /api/telegram/test`. Unknown keys are
  refused (`UNKNOWN_SETTING`), a non-numeric chat id is refused
  (`TELEGRAM_CHAT_INVALID`), and a token Telegram rejects is refused
  (`TELEGRAM_TOKEN_INVALID`) with nothing written.
* Console: a **Telegram** tab (`TelegramPanel.jsx`) — bot status, write-only token,
  chat id, optional verification bot, a verification on/off toggle, a test send,
  and an explicit "clear overrides" that falls back to `.env`.
* `SettingsStore.load_key/save_key/delete_key` for a non-section document that must
  not bump the runtime-settings version.

### Changed
* `tests/conftest.py` pins `AUTH_USERS_ENABLED`, `AUTH_REGISTRATION_ENABLED`,
  `AUTH_JWT_SECRET`, `AUTH_TELEGRAM_*`, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`
  off/empty, so a developer's `.env` — now holding real credentials — cannot change
  what the suite asserts.

### Verified
* `tests/test_telegram_settings.py` (14 cases): the token is encrypted at rest and
  absent from every response/audit row; a malformed token is refused without a
  lookup; a token Telegram refuses is not stored; chat id validation; clearing
  falls back to the deployment; reset; the HTTP save/read/test/reset flow; auth;
  and `orders_sent: 0` on a delivered test.
* Existing settings, auth, registration, console, notification, runtime and
  bootstrap suites still pass.

---

## [Unreleased] — Self-registration and Telegram verification (M1b)

A person can now create their own account and prove it with a one-time code
delivered to their Telegram chat. Both halves are **off by default**, and neither
grants authority: a verified account is a `viewer` and still cannot enable live
trading, which remains the Constitution Article 1 conjunction.

### Added
* `app/auth/telegram.py` — outbound-only code sender. No webhook, no command
  path, never throws; a failed delivery is reported, not raised.
* `app/auth/service.py` — `register`, `verify_telegram`, `resend_verification`.
  Codes are six digits, stored **only as SHA-256**, single-use, expiring and
  attempt-capped. Resend is throttled and its response is uniform for unknown or
  verified addresses.
* `POST /api/auth/register` (201), `/api/auth/verify-telegram`,
  `/api/auth/verification/resend` — public only because a client cannot present a
  token before it holds or has verified one.
* `AUTH_REGISTRATION_ENABLED` (false), `AUTH_REGISTRATION_ROLE` (`viewer`),
  `AUTH_TELEGRAM_VERIFICATION_ENABLED` (false), `AUTH_TELEGRAM_BOT_TOKEN`,
  `AUTH_VERIFICATION_CODE_TTL_SECONDS`, `AUTH_VERIFICATION_MAX_ATTEMPTS`,
  `AUTH_VERIFICATION_RESEND_SECONDS`. The app refuses to boot with registration on
  but no login, or verification on but no bot token.
* `users.telegram_chat_id`, `telegram_username`, `is_verified`, `verified_at` and
  the `auth_verifications` table (migration `0018`). Accounts created before this
  migration are grandfathered as verified.
* `db/bootstrap.py` now renders `server_default` into `ALTER TABLE ADD COLUMN`, so
  a required column is added to a populated table instead of quarantining it.
* Console: `LoginDialog.jsx` is a three-step dialog — sign in, create an account,
  enter the Telegram code — and `GET /api/auth/status` advertises
  `registration_available` and `telegram_verification_required`.

### Verified
* `tests/test_auth_registration.py` (23 cases): the login gate, hash-only storage,
  attempt cap, expiry, resend invalidation/throttle, refusals, the whole flow over
  HTTP and the public posture route.
* `tests/test_db_bootstrap.py`: the non-null, defaulted column is added in place
  to a populated `users` table and existing rows are grandfathered.
* Existing auth, console, security, settings, notification and migration suites
  still pass.

---

## [Unreleased] — Live transport: declared by a tool that refuses to half-declare

"Go live" is two different things in this codebase, and only one is a deployment
switch:

* a **live account**, whose sessions derive their host from the account's own
  environment — no `.env` change, and the path the console already drives;
* a **live deployment transport**, which points the *shared* adapters at a live
  broker. The deployment cTrader adapter also serves market data, so declaring a
  live host while the stored token belongs to a demo account replaces a working
  feed with an authentication failure.

### Added
* **`scripts/declare_live_transport.py`** — `--check` (default), `--probe`,
  `--apply`, `--revert` for `--broker ctrader|mt5|both`. `--apply` requires
  `--probe`, exists without `--force`, and writes nothing while any precondition
  fails. It never prints a credential and cannot place an order.
  * cTrader: conjunction, execution switch, API approval, credentials, numeric
    account id, unexpired token, and a read-only **live** session probe that
    proves the token is live. A demo token is refused by the live host
    (`CTraderProtocolError: Unexpected cTrader payload type 2142`) — the probe is
    mandatory precisely because that mistake would silently break market data.
  * MT5: connector on, `MT5_BRIDGE_URL` **and** `MT5_BRIDGE_TOKEN`, gateway health.
  * Writes are atomic and preceded by `backups/<timestamp>/.env.live-<broker>`
    (`.env.revert-<broker>` for `--revert`).
* **`docs/LIVE_TRANSPORT.md`** — the two paths side by side, the exact console
  steps for a live account, what the script enforces, and what still gates an
  order afterwards (conditions 8–10).
* `tests/test_declare_live_transport.py` (9 cases): the conjunction is a blocker
  not a warning, an expired token blocks, a missing gateway/token blocks, the
  change set is exact, `rewrite_env` replaces/appends/backs up and is idempotent,
  `--apply` is refused and writes nothing while the deployment does not permit
  live, and `--revert` restores the demo declaration.

### Verified
* `declare_live_transport.py` (no arguments): cTrader ready to declare, MT5
  refused with `MT5_BRIDGE_URL`/`MT5_BRIDGE_TOKEN` empty; exit 1 and `.env`
  untouched.
* `--broker ctrader --apply` (no probe): exit 1, "`--apply` requires `--probe`",
  `.env` unchanged.
* `--broker ctrader --probe`: the live session is refused because the stored token
  is a demo token — the guard that protects the market-data feed.

### Not done here, on purpose
The declaration itself is **not applied**: no live cTrader token and no Windows
gateway exist on this machine, and flipping the shared adapter without them would
break the demo feed rather than enable anything. Conditions 8–10 (per-account
authorisation, `execution_mode=live`, released kill switch) are untouched.

---

## [Unreleased] — Closed: the cTrader engine-start defect

**The defect.** Every cTrader engine failed at startup with

```
ValueError: Unsupported symbol '1.XHKG'. Supported: EURUSD, GBPUSD, USDJPY, …
```

raised from `app/broker/ctrader_execution_transport.py:symbols()` via
`app/engines/worker.py:startup() → adapter.connect()`. The per-account adapter was
handed **every** symbol the broker lists (the demo account reports 1,004, FX
beside stocks, indices and CFDs) and `symbols()` called `get_instrument()` on each
one, so the first foreign ticker aborted the connect. No cTrader account could
start an engine, live or demo.

### Fixed
* **`app/engines/factory.py` — `supported_symbol_map()`.** The broker's ids are
  restricted to the instruments this platform models before they are written into
  the per-account overlay, and a configured `CTRADER_SYMBOL_SUFFIX` is stripped so
  `EURUSD.pro` maps to `EURUSD`. The dropped count is logged
  (`ctrader_symbol_map_restricted`), and the first id wins if a broker lists one
  instrument twice, so the engine never silently moves to another contract.
* **`app/broker/ctrader_execution_transport.py` — `symbols()`** skips a configured
  symbol outside the instrument table instead of passing it to
  `get_instrument()`. Defence in depth: either half is sufficient, and neither
  invents a specification for a symbol it does not know.
* `tests/test_engine_symbol_map.py` (6 cases: restriction, suffix stripping,
  suffixed foreign symbols, case/padding, duplicate listing, empty map) and a
  transport test that an unknown id is skipped while the FX records survive.

### Verified against the live demo broker
The exact call that produced the traceback now completes:

```
adapter built; instruments: ['AUDUSD','EURUSD','GBPUSD','NZDUSD','USDCAD','USDCHF','USDJPY']
startup: {'started': True, 'mode': 'demo', 'entries_blocked': False,
          'reconcile_status': 'reconciled: 0 open position(s), risk 0.00; entries allowed',
          'equity': 997.86, 'positions': 0}
```

No order was placed: `startup()` connects, reconciles and reads account facts;
entries are only proposed by a cycle, and the kill switch is still engaged.

### Still open (and not closable from here)
* **MT5 demo account `AUDI A` has no stored credentials** and there is no Windows
  gateway host — both are operator inputs (`docs/MT5_BRIDGE.md`).
* **Conditions 8–10**: no account is live-authorised, both run `execution_mode=demo`,
  and the durable kill switch is engaged (`operator emergency stop`, 08:14) with
  order submission paused. Releasing it and starting engines is an operator
  decision, not a defect.
* **No live broker transport is declared** (`CTRADER_IS_DEMO=true`, MT5 gateway
  absent), so even a satisfied conjunction has no real order book to reach.

---

## [Unreleased] — MT5 on, and the three navigation/workflow gaps closed

### Changed (`.env`)
* **The MT5 connector is switched on as a real demo connector.** `MT5_ENABLED=true`,
  `MT5_ENVIRONMENT=demo`, `MT5_SIMULATED=false`. `MT5_SIMULATED=false` is the
  honest choice: with it `true` the connector answers from an in-process
  simulator, so balances and fills no broker produced would appear under an MT5
  account. Until `MT5_BRIDGE_URL`/`MT5_BRIDGE_TOKEN` point at the Windows host,
  every MT5 session refuses with `MT5_GATEWAY_NOT_CONFIGURED` — a named gap, not
  an invented account. `MT5_LIVE_TRADING_ENABLED` stays false. Verified:
  `/api/mt5/status` reports `enabled=true, environment=demo, simulated=false,
  permitted=true, gateway_configured=false`, and the live conjunction is
  unchanged (`blocking_reasons=[]`).

### Added
* **Settings deep links** (`SettingsCentre.jsx`). Pages that name a tab now pass
  it: Strategy → *Strategy configuration*, Risk → *Risk management*, Accounts /
  Brokers / Command Centre → *Account registry*. The request is validated against
  the real tab list and goes through the same unsaved-changes guard as a click.
  Verified with real clicks in headless Chrome: all three land on the named tab.
* **`BringUpChecklist`** (`AccountRegistryPanel.jsx`) — what still blocks the
  account (engine, credentials/OAuth, verified session, execution mode, live
  authorisation), each tick read from the account payload, plus the fallback
  "Register the engine" action if auto-registration was refused.
* **Per-account Command Centre rows.** `/api/command-centre` already lists every
  account; the page used to collapse them into five broker+environment scopes, so
  a second cTrader demo account's engine was invisible. It now renders one row per
  account with readiness from `GET /api/accounts/{id}/readiness` (falling back to
  the scope's reason from `/api/status`), and still shows a row per scope that has
  no account so the live scopes stay visible.
* **Per-account Accounts switcher.** Every registered account gets its own
  selectable chip (the adapter-level cTrader chip is dropped when accounts exist),
  and "Read this account" opens *that* account's own broker session on request.
  Switching a tab still reads nothing. Verified against the live API: the demo
  account snapshot returns balance 997.86 USD from its own session.
* `tests/test_console_navigation.py` (6 static checks) covering all three gaps.

### Changed (API contract)
* **`POST /api/accounts` registers the engine.** The registry row and its engine
  record were two ceremonies, so a created account looked tradable while
  `/api/engines` had never heard of it. Creation now calls
  `register_engine` (idempotent, leaves it `STOPPED`), returns the account with
  its `engine` and `engine_registered_on_create: true`, and reports a refusal as
  `engine_registration_error` instead of losing the account. Consequence:
  `POST /api/accounts/{id}/engine` on a freshly created account answers **200**
  (already registered) where it used to answer 201; `tests/test_accounts.py` is
  updated to the new contract.

### Fixed
* **`GET /api/accounts` reports each account's engine.** `list_accounts()` never
  selected the engine record, so the registry table's Engine column read "—" and
  every account looked unregistered even when its engine existed. The list now
  outer-joins `trading_engine_records` and returns `engine` per row (``None`` when
  there is none); `tests/test_accounts.py` covers one account with an engine and
  one without.

### Changed (tests)
* `tests/conftest.py` pins `MT5_ENABLED/MT5_ENVIRONMENT/MT5_SIMULATED/
  MT5_BRIDGE_URL/MT5_BRIDGE_TOKEN/MT5_LIVE_TRADING_ENABLED` for the same reason it
  already pinned authentication and `ALLOWED_HOSTS`: those tests call `Settings()`
  bare, so a workstation `.env` that enables the connector rewrote what
  `test_mt5_config.py` proves about a missing value.

### Verified
* `cd frontend && npm run build` — compiles; `smoke.mjs` with the key: 7 routes,
  zero exceptions, zero 4xx.
* Click-through: `#strategies → "Configure in settings" → #settings / Strategy
  configuration`; `#risk → "Open settings" → Risk management`;
  `#accounts → "Add account" → Account registry`.
* `pytest` — **1424 passed** (1417 before, plus the 7 new checks).
* Live: both registered accounts now carry an engine record
  (`CTRADER 1 ctrader demo`, `AUDI A mt5 demo`), MT5 connector permitted with the
  gateway named as the missing piece.

---

## [Unreleased] — Live enablement on this workstation: Article 1 conditions 1–7

**What was asked.** Set the five Article 1 conditions the console listed as
missing, so this deployment may permit real money.

**What that required.** Condition 1 (`APP_ENV ∈ {staging, production}`) is also
the *production gate* (`docs/CONSTITUTION.md` 1.4), and `app/config.py`
`_environment_guard` refuses to boot a deployed process on SQLite. Enabling
`LIVE_TRADING_ENABLED` with any remaining gap is itself refused at import, so the
change is atomic by construction: either the whole set holds or the app will not
start.

### Changed (`.env` only — no code, no account, no broker declaration)
* `APP_ENV=development` → `staging`.
* `DATABASE_URL` → `postgresql+psycopg://…@127.0.0.1:5544/forex`. A dedicated
  PostgreSQL 16 container (`mtaggrid-pg`, volume `mtaggrid_pgdata`, bound to
  loopback only) was created because the staging gate refuses SQLite. Schema at
  alembic `0017`; every row copied from the SQLite file (30 tables, 35 046 rows
  including 32 574 candles), row counts compared table by table — all match —
  and all 19 integer identity sequences resynced to `max(id)`.
* `LIVE_TRADING_ENABLED=true`, `EXECUTION_ENVIRONMENT=live`,
  `LIVE_TRADING_ACKNOWLEDGEMENT=I ACCEPT THE RISK OF REAL-MONEY LOSS`, and
  `API_AUTH_ENABLED=true` + `API_KEY` (48 chars) + `ALLOWED_HOSTS=127.0.0.1,localhost`.
* `CTRADER_DEMO_AUTOTRADE_ENABLED` and `AUTOTRADE_SCHEDULER_ENABLED` → `false`.
  Not a free choice: `app/config.py` refuses `CTRADER_AUTOTRADE_ENABLED` on a
  demo-declared broker while `EXECUTION_ENVIRONMENT=live`, and refuses a
  scheduler whose driver is disabled. Per-account engines (M4) do not read
  either flag and remain the supported order path.

### Verified
* A fresh settings load reports `live_blocking_reasons == []`,
  `live_trading_permitted == True`, `is_safe == True`.
* `GET /api/status` (with the key) reports `live_trading.permitted=true`,
  `blocking_reasons=[]`, `execution.environment=live`, `live_allowed=true`,
  `demo_allowed=true`; without the key it answers `401`.
* The registry is intact on PostgreSQL: both accounts, the cTrader credential
  blob still decrypts, runtime settings at version 1, both engines still recorded.
* `smoke.mjs` against `/app/` with the key injected: six routes render, zero
  exceptions, zero 4xx. Without a key the console opens its *API key required*
  dialog (`prompt=true`), so the new authentication is reachable from the browser.

### Deliberately **not** enabled
Conditions 8–10 are untouched: no account carries `live_trading_authorised`, no
account runs `execution_mode=live`, and the durable kill switch is still engaged
(`halted=true`, `restrictions.paused=true`). The brokers remain demo-declared
(`CTRADER_IS_DEMO=true`, `MT5_SIMULATED=true`, `MT5_ENABLED` absent), so no live
broker transport is open. Both engines are still `ERROR` — the cTrader one on the
`ctrader_execution_transport.symbols()` symbol-map fault recorded in the audit —
so nothing can trade until that is fixed.

**Rollback:** `.env` and a consistent SQLite copy are in `backups/<timestamp>/`
(gitignored). Restoring both resumes the previous locked posture; the container
can be stopped with `docker stop mtaggrid-pg`.

**Recreating the datastore** (credentials live only in `DATABASE_URL`):

```bash
docker run -d --name mtaggrid-pg --restart unless-stopped \
  -e POSTGRES_USER=forex -e POSTGRES_PASSWORD=<the password in DATABASE_URL> \
  -e POSTGRES_DB=forex -p 127.0.0.1:5544:5432 \
  -v mtaggrid_pgdata:/var/lib/postgresql/data postgres:16-alpine
.venv/bin/alembic upgrade head      # reads DATABASE_URL from .env
```

**Test suite note.** `APP_ENV=staging` makes `ALLOWED_HOSTS` mandatory, and
`app/security.py` then installs `TrustedHostMiddleware`, which rejects the test
client's `testserver` host. `tests/conftest.py` now pins `ALLOWED_HOSTS=""`
next to its existing `API_AUTH_ENABLED=false` pin, so a deployed `.env` can
never change what the suite asserts; the full suite passes unchanged.


---

## [Unreleased] — M10: console parity — five surfaces the backend already had

**The finding.** A frontend audit against the whitepaper and the constitution
found six capabilities the API supported and the browser could not reach, plus
five sentences in the console that had become **false** when AM-1/AM-2 made live
trading reachable. Nothing in the backend needed a new authority; one thing needed
a new fact (a public auth posture), and four needed a surface.

### Added
* **`POST /api/engines/bulk`** (`app/api/routes_engines.py`) — one control action
  (`start|pause|resume|stop|restart|reconcile`) applied to every registered engine
  or to a chosen `account_ids` subset. Each engine is attempted independently and
  the response reports `accepted` / `refused` per engine, so one account's refusal
  never hides another's start. It grants nothing: every engine still passes the
  supervisor's own execution-mode, strategy, credential and environment gates.
* **Engine Fleet console page** (`frontend/src/pages/Engines.jsx`, nav
  *Engine Fleet*) — the fleet surface that was missing: every engine with state,
  desired state, heartbeat staleness, ticks, orders/rejected and per-row control,
  plus fleet start/pause/resume/reconcile/stop and the existing emergency stop.
  Engines were previously startable only one at a time, inside Settings → Account
  registry → select an account.
* **`GET /api/auth/status`** (public) — `api_key_required`, `users_enabled`,
  `user_login_available`, `roles`. Deliberately uninformative: no person, no
  address, no lockout. Listed in `API_AUTH_PUBLIC_PATHS` because the console must
  choose its sign-in surface *before* it holds a credential.
* **Console sign-in** (`frontend/src/components/LoginDialog.jsx`, `lib/api.js`) —
  email + password → token pair, `Authorization: Bearer`, one silent
  refresh-and-retry on a 401, identity + role in the header, sign-out. Drawn only
  when the server says the login is usable; a deployment with
  `AUTH_USERS_ENABLED=false` keeps the API-key prompt unchanged.
* **Account editing** (`AccountEditForm` in `AccountRegistryPanel.jsx`) — name,
  currency, leverage, strategy, risk profile, symbols, timeframes, execution mode
  and enabled, sent as a PATCH of changed fields only. `broker` and `environment`
  stay fixed and the form says why. Previously the only way to change an
  account's strategy was to retire it and create a replacement.
* `tests/test_console_live_copy.py`, `tests/test_console_auth.py`; 6 bulk tests in
  `tests/test_engines_api.py`; 3 posture tests in `tests/test_auth_api.py`.

### Fixed
* **Settings → Account management rendered a blank console.** The live-posture
  card lives in `AccountsPanel`, but the values it renders were declared in
  `BrokersPanel`'s scope, so the first click on that tab threw
  `ReferenceError: livePermitted is not defined`, React unmounted `#root`, and
  every tab opened afterwards looked empty. The posture is now derived where the
  card is, `SettingsCentre` passes `status` to `AccountsPanel`, and
  `scripts/tabs.mjs` + `tests/test_console_smoke.py` click all fourteen tabs in a
  real browser so a component that throws on first render cannot pass the suite —
  `smoke.mjs` only renders pages, and a tab is component state rather than a URL.
* **cTrader live onboarding stopped at its last step.** `POST
  /api/ctrader/oauth/token` writes the *first* credential blob on a fresh account,
  so it is the call that must carry `acknowledge_live`; the console never sent it
  and the server answered `LIVE_ACKNOWLEDGEMENT_REQUIRED`. The session panel now
  collects the acknowledgement for a live account, blocks the exchange without it
  and passes it (`endpoints.oauthExchange(..., acknowledgeLive)`).
* **Five false statements removed from the console** — `Accounts.jsx` ("not read or
  traded", "Live institutional — LOCKED"), `settings/panels.jsx` and
  `Brokers.jsx` ("no live account is read or traded by this build", "this build
  cannot place a live order"), `Automation.jsx` ("Live broker order routing —
  LOCKED", "Live routing stays locked"), `AccountRegistryPanel.jsx` ("Live MT5
  accounts are refused"). Each now renders `/api/status.live_trading`
  (`permitted`, `authorised`, `blocking_reasons`). Article 4 is about honesty in
  both directions: a console that denies a capability is as misleading as one
  that over-claims.
* `app/api/routes_market.py` `/api/meta` and `routes_system.py` `/api/status`
  report `auth.users_enabled` / `auth.user_login_available` beside the existing
  API-key posture.

### Unchanged (deliberately)
No new order route, no live-enable flag, and no permission read from a browser,
a role or a database row: live trading is still the ten-condition conjunction,
a per-account authorisation and — for MT5 — `MT5_BRIDGE_ALLOW_LIVE` on the Windows
host. The fleet page cannot start a live engine on its own, the sign-in dialog
cannot grant one, and the account editor refuses `broker`/`environment`.

---

## [Unreleased] — M9 / AM-2: MT5 **on** and cTrader **on** (no broker is demo-only by construction)

**The amendment.** AM-1 made live trading *representable*; four adapter-level
refusals still made it *unreachable*, so a production deployment could not be run
with either broker actually on. AM-2 removes them and puts the safety back where
it belongs — the ten-condition conjunction, the production gate, the per-broker
transport switches, the Windows gateway's own switch and the per-account
authorisation. "Locked" is a missing feature, not a safety property.

**The four refusals, and what replaced them**

| Refusal | Now |
| --- | --- |
| The Windows gateway rejected `environment="live"` and re-checked *demo* before every order | It accepts a live session only when its own `MT5_BRIDGE_ALLOW_LIVE=true` **and** the request claims an authorisation, then verifies the terminal's real account matches the declaration — in both directions |
| `MT5_ENVIRONMENT` had to be `demo`; `MT5_LIVE_TRADING_ENABLED` was refused outright | A live session opens behind `MT5_LIVE_TRADING_ENABLED` + the AM-1 conjunction, and reaches the new tenth state `LIVE_VERIFIED` |
| The cTrader read-only provider refused a live declaration ("outside the safety scope") | A read may reach a live broker (it places no order) when the host and the declaration agree — and only then |
| `TRADING_MODE=live` and the live signal-to-order driver were refused | `TRADING_MODE=live` is legal, and refuses to boot unless every live condition holds; the autotrader driver follows the account's environment |

### Added
* `MT5_BRIDGE_ALLOW_LIVE` (default `false`) and `mt5_bridge_account_environment`
  on the Windows gateway; `live_authorised` on the session request/HTTP payload.
* `MT5ConnectionState.LIVE_VERIFIED` (tenth state) and
  `MT5Link.{environment,verified_live,verified}`; `MT5ConnectionState.VERIFIED_STATES`.
* `Settings.analysis_mode_label` — a simulated record stays labelled `paper` even
  on a `TRADING_MODE=live` deployment (Article 1.8).
* `CTRADER_AUTOTRADE_ENABLED` as the honest alias of
  `CTRADER_DEMO_AUTOTRADE_ENABLED` (the legacy name keeps working).
* `tests/test_live_brokers.py` (27 tests) and `docs/M9_PLAN.md`.

### Changed
* `app/config.py`: `ALLOWED_TRADING_MODES` gains `live`; `TRADING_MODE=live`
  requires the conjunction; the autotrader driver validates against the
  account's environment instead of a demo-only rule.
* `app/broker/mt5_connection.py`: `refusal()` opens `live`; `connect()` passes the
  declared environment and verifies with `verify_live_environment`; a live
  heartbeat demotes an account that turns into a demo (and the mirror case).
* `app/broker/ctrader.py`: a live declaration is accepted when the host agrees; a
  forged mismatch still raises `CTraderNotAuthorised`.
* `app/execution/authorisation.py`: `permits_broker("ctrader")` accepts a live
  account when `live_allowed`.
* `app/broker/mt5.py`: a verified live account is healthy when the deployment
  declared and permits live; an unpermitted one is still `live_account_refused`.
* `app/api/routes_mt5.py`: session start reports the real link state; `/status`
  reports `live_trading_permitted`, `live_permitted` and `live_blocking_reasons`.
* `scripts/verify_ctrader.py`: verifies a live declaration (host agreement)
  instead of refusing it.
* The console: the MT5 panel shows `LIVE: PERMITTED/LOCKED` from the server
  instead of a hardcoded `DISABLED`; the cTrader panel shows the declaration
  instead of "demo only".
* `docs/CONSTITUTION.md` (AM-2), `docs/WHITEPAPER.md`, `docs/ARCHITECTURE_AUDIT.md`
  (D11, D12), `docs/PROJECT_STATUS.md` (M9), `.env.example`,
  `.env.production.example`.

### Unchanged (deliberately)
Ten-condition conjunction in one property; live impossible under
`APP_ENV=development|test`; no HTTP order route; no funding path; idempotent
order ledger; durable kill switch and daily counters; per-account authorisation
recorded with an actor and a timestamp; encrypted credentials never returned;
simulated money labelled; a restart never re-arms trading; a broker whose
reported environment disagrees with the declaration is still refused.

---

## [Unreleased] — M8 / AM-1: live trading, MT5 live and cTrader live become *possible* (and still non-accidental)

**The amendment.** Article 1 of the constitution said live trading was
"unrepresentable": `LIVE_TRADING_ENABLED` and `MT5_LIVE_TRADING_ENABLED` were
rejected by validators, `CTRADER_IS_DEMO` had to be `true`, and four separate
adapter layers raised `LIVE_ACCOUNT_LOCKED`. That is the right posture for a
research build and the wrong posture for production: an operator with a funded
account could not trade it, and the per-account "live authorisation" workflow
could only ever record a request. Amendment **AM-1** replaces impossibility with
a **ten-condition conjunction** implemented once, in
`Settings.live_trading_permitted`, and consumed by every gate.

| # | Condition |
| --- | --- |
| 1 | `APP_ENV` in `{staging, production}` — a laptop or CI can never trade live |
| 2 | `LIVE_TRADING_ENABLED=true` |
| 3 | `EXECUTION_LAYER_ENABLED=true` |
| 4 | `EXECUTION_ENVIRONMENT=live` |
| 5 | `LIVE_TRADING_ACKNOWLEDGEMENT` equals the documented phrase |
| 6 | `API_AUTH_ENABLED=true` with a legal key |
| 7 | `EXECUTION_ENABLED=false` (the retired research flag stays refused) |
| 8 | that account carries a recorded live authorisation (actor + timestamp) |
| 9 | that account runs `execution_mode=live` |
| 10 | the kill switch is released and the daily counters are intact |

### Changed — the gates, not just the docs
* `app/config.py`: the three hard refusals became conditional; `live_blocking_reasons`
  names the missing condition; `mt5_connector_ready` understands a live
  environment; a cTrader host and its declaration must agree in **both**
  directions.
* `app/execution/authorisation.py`: `live_allowed` now requires the deployment
  conjunction *and* the layer's own environment/phrase; `broker_order_capable`
  includes live. A real layer-only live config is **no longer** sufficient.
* `app/accounts/service.py`: live authorisation **activates** when the
  conjunction holds (it used to be unreachable code).
* `app/accounts/session_service.py`, `app/broker/mt5_account.py`,
  `mt5_connection.py`, `ctrader_account.py`, `ctrader_session.py`,
  `ctrader_execution.py`, `ctrader_execution_transport.py`,
  `ctrader_account_execution.py`, `app/engines/factory.py`: demo-only checks
  became environment-aware checks, each requiring the conjunction **and** the
  account's own authorisation; `verify_live_environment` is the mirror of
  `verify_demo_environment`.
* `app/engines/worker.py`: `submits_to_broker` covers `demo` **and** `live`;
  paper and disabled never submit.
* API/console report `live_trading_permitted` + `live_blocking_reasons` instead of
  a hardcoded `False`; the console lists the missing condition.

### Added — proof
`tests/test_live_enablement.py` (25 tests): every condition is load-bearing; the
development gate outranks every flag; MT5 live needs its own switch, a real
terminal and the account authorisation; cTrader live needs the live host and the
real orders session; an environment mismatch is refused both ways; the worker
submits in live; and `/api/orders|execute|funding|withdraw` still return
`403 EXECUTION_UNAVAILABLE` with live enabled.

### Unchanged on purpose
No funding path, no HTTP order route, idempotent ledger, durable kill switch and
daily counters, encrypted credentials never returned, engine recovery returns
`STOPPED`, and `EXECUTION_ENABLED=true` is still rejected at start-up. M8 adds no
schema change, so the rollback is an environment flag plus a restart.

---

The Execution permissions tab showed a **Permission matrix** — live `LOCKED`, demo `AUTHORISED`,
paper `AVAILABLE`, kill switch `RELEASED`, data `STALE` — and did not mention `restrictions.paused`,
which was **true**. So the one tab an operator opens to ask "can this deployment place an order?"
answered with a matrix that said the kill switch was released, while every submission was being
refused with `EXECUTION_PAUSED`. The pause *was* editable on that same tab (the `Pause order
submission` field), which made the omission worse: the answer and the control disagreed.

### Fixed — the matrix includes the runtime pause
`Order submission (runtime pause)` is a row beside the kill switch, reading `PAUSED` when set, with
the server's own note and the instruction to clear it with the field below. Verified live:
`… Kill switch | RELEASED | Order submission (runtime pause) | PAUSED | Order submission is paused
by the runtime settings: the engine refuses with EXECUTION_PAUSED. Paper entries are unaffected.`

The shell now also carries an `ORDERS PAUSED` chip on every page (added with the status payload
during the Activity & Audit pass), so the state is not discoverable only here.

### Confirmed working, not changed
The rest of the centre held up under inspection: schema-generated forms (fields, bounds and labels
from `/api/settings`, so the form cannot drift from validation), only changed fields sent on save,
per-field server errors mapped back, an unsaved-changes guard on tab switches, the
"restart/reconnect required" callout (live: *Reconnect required for: routing*), the
load-rejected-on-boot callout, and Settings changes flowing into the audit trail the Activity page
now displays.

### Verification
* Browser (CDP) at 1440 and 390: matrix with `PAUSED`, the explanatory line, the `Pause order
  submission` toggle in the form, `ORDERS PAUSED` in the shell, `Reconnect required for: routing`
  in the pending callout. **No horizontal scroll at either width**; the only scrolling element is
  the 14-tab strip inside its own container.
* Full suite green.

---


The page showed process counters and a browser-session list, and stated in a callout that it was
"a convenience view, not the audit trail". The audit trails existed — `/api/settings/audit` (36
configuration changes) and `/api/command-centre/activity` (the lifecycle store) — and **no page in
the console showed either**.

### Added — three records, kept separate
Tabs with live counts: **Execution activity** (the append-only lifecycle feed — stage, broker,
outcome, code, message), **Configuration audit** (every accepted *and rejected* settings change,
with actor, source, version and the fields that actually differed, e.g.
`paused: false → true`), and **This browser session** (unchanged, still labelled local-only).

The change diff was checked against the payload rather than assumed: entries that report
"no field differs" really do carry identical old and new values — a reset that landed on the same
values, not a broken comparison.

### Fixed — a runtime pause that blocks every order was invisible
The audit line led to it. `restrictions.paused` was **true**, and `ExecutionEngine.submit` refuses
with `EXECUTION_PAUSED` while it is set — so every broker order in this deployment would be
refused. Nothing in the console said so: `/api/status` did not carry it, the shell showed no chip,
and Automated Trading would still offer Cycle and Ticket.

Now:
* `/api/status.restrictions` reports `paused` plus a note naming `EXECUTION_PAUSED`, and fails
  **closed** (reports paused) if the settings store cannot be read;
* the shell shows an **`ORDERS PAUSED`** chip on every page;
* Cycle and Ticket are withdrawn with the reason "order submission is paused by the runtime
  settings (EXECUTION_PAUSED); clear it in Settings → Restrictions" — *after* the connection
  prerequisite, because "press Connect first" is the step that comes first.

### Verification
* `tests/test_api.py` (+1): `restrictions` is present, matches `runtime.execution_paused()`, and
  its note names the code.
* `tests/test_autotrader_api.py` (+1): with a connected adapter and a paused runtime, Cycle and
  Ticket are off and the reason names `EXECUTION_PAUSED`.
* Browser (CDP, clicking the sidebar) at 1440 and 390: tabs `Execution activity 8 ·
  Configuration audit 36 · This browser session 0`, the audit rows with real diffs, the
  `ORDERS PAUSED` chip, **no horizontal scroll and no clipping** at either width.

### Left for you
The pause is **still engaged**. Clearing it is a settings change with consequences, so it is your
call: Settings → Restrictions, `paused: false`.

---


The page offered a **browser-local inbox** — "Add test" appended a row to React state, persisted
nothing, sent nothing — while the backend had a durable event log the whole time:
`/api/notifications/events`, **369 rows**, each with severity, category, account, engine and a
delivery record. A list that lives in one tab looks like history, which is why it had to go.

### Added — the recorded events
Newest first, filterable by severity, category and delivery outcome, with a 25/50/100 window.
Every row shows its **delivery status and the error when there was one**, because an event that
failed to send is still the audit trail. Live: `CHANNEL none · SENT 0 · SUPPRESSED 0 · FAILURES
0 · EVENTS DEFINED 26`, and "No channel is configured, so every event is recorded and delivery
is skipped — the log is the audit trail, not the message."

### Added — message preview
`POST /api/notifications/preview` renders a message exactly as the notifier would, using the
same template, without sending. Verified live: `[MtaaGrid Auto] risk_rejected / Signal refused
by the risk gate`, under a badge reading `NOTHING IS SENT`.

### Fixed — the "test notifications" button wrote CRITICAL exceptions
The event log made it visible: five `system_exception` rows at severity **critical** whose
message was *"Settings test message: notifications are configured correctly."* The Settings
button reused `system_exception`, which `classify()` maps to `("critical", "system")` — so
every connectivity check wrote a fake alarm into the durable log, and would page somebody once
a channel existed.

A dedicated **`notification_test`** event now carries it, classified `info`/`system` and added to
the delivery policy list so a real channel still renders it. Verified live: the newest event is
`378 notification_test · info · system`.

The five historical rows are **left in place**: deleting audit records to tidy a report is worse
than the report showing what happened.

### Removed — the local inbox
Gone, with the reason stated in the page's own header comment. `tests/test_notifications_console.py`
(4) fails if `setInbox`, a local inbox heading or the add-a-row button returns, and asserts the
page still reads both server endpoints and still says it has no command channel.

### Verification
* `tests/test_notifications_console.py` (4 new) plus the existing notification suites: green.
* `tests/test_settings_api.py` (+1): a connectivity test is recorded as `notification_test` /
  `info` / `system`, never as a critical exception.
* Browser (CDP, clicking the sidebar) at 1440 and 390: channel card (26 events defined), preview
  panel rendering a real template, event list with severity and delivery badges, filters
  populated from the response (`info/warning/error/critical`, seven categories), **no
  horizontal scroll and no clipping at either width**.

---

## [Unreleased] — Economic Calendar: five invented rows replaced by the session policy nobody could see

The page listed five rows marked "sample placeholder" and said `SAMPLE DATA`. It was honest, and
it was still the wrong page: a populated-looking calendar gets read, and the thing an operator
actually needs — **is trading allowed right now, and by which rules?** — was not on any page.

### Added — `session` on `/api/status`, and the page reports it
`session_view()` calls the same `session_allows()` the risk gate calls, so the console cannot
disagree with the engine. It reports: whether the filter is **enforced**, the verdict and its
reason, the weekday and whether it is currently a weekend, the enabled session windows with
which are open now, the trading days, the daily window, and `next_open` — found by asking the
policy, not by re-deriving the rules in JavaScript.

Measured live, and it is the finding: on a Saturday, with the filter **disabled**, the verdict
is `ENTRY ALLOWED NOW: yes — session filter disabled`, `WEEKEND NOW: yes`, and
`BLOCK WEEKEND ENTRIES: ON — NOT IN FORCE`. A configured weekend block that is not in force
looks identical to an active one unless a page says so; none did.

### Removed — the fabricated rows
The five placeholder events are gone, with the reason stated on the page: no provider is
configured, so no events are shown, and adding them needs a calendar API plus a store.

### Verification
* `tests/test_api.py` (+2, 32 total): `/api/status.session` carries every field the page
  renders, four sessions with boolean `open_now` and UTC windows, and — when the filter ships
  disabled — `allowed: true`, a `disabled` note and `next_open: null`; and with an enforced
  policy on a Saturday, `allowed: false`, `reason: "weekend"`, and `next_open` resolving to a
  **Monday**.
* Browser (CDP, clicking the sidebar) at 1440 and 390: `FILTER DISABLED`, the reason, weekend
  flag, four session windows (`london` and `new_york` open at 14:13 UTC), the policy tiles, and
  no event table. **No horizontal scroll at 1440**; at 390 the sessions table scrolls inside
  its own container.

---

## [Unreleased] — Portfolio Analytics: an empty paper ledger, while the broker curves sat unused

The page was paper-only, and the paper ledger has no closed trades — so both charts rendered
"no data" while `/api/autotrader/performance` held real equity snapshots for `ctrader_demo`
(10 points, $998.68 → $997.86) and `mt5_demo` (12 points, $10,000.00).

### Added — accounts, reported separately
One panel per scope from `/api/autotrader/performance`: the broker's own `equity_series` chart,
last equity and balance, snapshot count, and the realised summary — including the honest gap,
**"closed positions 1 · net realised Unavailable (1 with no broker cost report)"**, because the
ledger has a closed position the broker never priced. Live scopes read `LIVE_TRADING_LOCKED`;
`mt5_demo` shows its own curve. Nothing is summed across scopes, which is the rule this page
already stated and now demonstrates.

The paper scope is labelled **INTERNAL LEDGER** and points at the charts above: it has no
session, and `NO SESSION` was broker vocabulary applied to an internal ledger.

### Fixed — eight tiles that looked like portfolio totals were six-paper / two-research
Row of unlabelled KPIs under a page badge reading `NEVER MERGED`: **Closed trades 0** invited
"the portfolio has no trades" when `ctrader_demo` has a closed position, and **Backtests
stored 96** is not an account figure at all. Split into two labelled cards:

* **Paper ledger** — balance, equity, closed trades, win rate, profit factor, expectancy, with
  "simulated account · no broker figure is included here";
* **Research** — signals and backtests stored, "deployment-wide counts, not a balance and not an
  account".

The two paper charts are titled `Paper realised P&L per trade` and `Paper equity path`, so they
cannot be read as broker curves.

### Fixed — the "trade by trade" chart was the equity path drawn twice
`SignedBars` was fed the **running total**, so the bar chart and the equity path below it were
the same series with different origins — while the chart's accessibility label claimed
"Signed realised P&L, trade by trade". The bars now carry per-trade P&L (wins green, losses
red) and the accessibility label matches: "Signed realised P&L for each closed trade".

### Fixed — a caller-specific empty state
`SignedBars` always said "No daily P&L yet.", which is wrong on a page about trades.
It takes an `emptyLabel` now (default unchanged) and this page passes
"No closed paper trades yet."

### Verification
* Browser (CDP, clicking the sidebar) at 1440 and 390: the `Paper ledger` and `Research` cards,
  the per-trade chart with its own empty state, five scope panels, two live equity curves with
  real values, the unreported-cost caveat, and `LIVE_TRADING_LOCKED` on both live scopes —
  **no horizontal scroll, zero clipped elements at either width**.
* Full suite green.

---


`POST /api/backtests` has always accepted a `strategy` and refuses an unknown key with a
`400` code. The page never offered the choice and never sent it, so **all 20 stored runs were
`ema_trend_rsi_adx`** — measured, not assumed — while the sweep engine behind the same
registry had been driving all seven for several commits.

### Added — a strategy selector
Populated from `/api/strategies`, defaulting to the registry's first entry (the server
default), with the strategy's human name as the field hint. Verified live: the select lists
`ema_trend_rsi_adx · ema_cross · rsi_reversal · macd_momentum · breakout ·
multi_confirmation · hybrid_regime`, and a run of `rsi_reversal` was stored and loaded
(`EURUSD · H1 · rsi_reversal · 2 trades`).

### Added — run parameters, so a stored run can be repeated
`params.config` records the configuration that produced the signals, plus spread, commission
and the starting-balance source. It now renders as a disclosure under the equity curve.

### Fixed — the run record stored an empty configuration
Chasing that panel found the real bug: `Strategy.params()` was overridden by `ema_trend` only,
so **every other strategy persisted `config: {}`**. Run 78 (`rsi_reversal`) proves it — the run
was stored, the strategy was named, and the parameters that produced it were lost. `ema_cross`
had the same hole and had simply never been backtested.

`Strategy.params()` now includes any config exposing `to_dict`, so a new strategy inherits the
behaviour instead of silently omitting it. Verified: run 79 stores
`{rsi_period: 14, atr_period: 14, rsi_oversold: 30.0, rsi_overbought: 70.0, adx_max: 20.0,
atr_stop_mult: 1.5, reward_risk_target: 2.0}`.

### Fixed — stored runs did not say which strategy produced them
The record had `strategy` all along; the table had no column for it. Added, so 20 rows that
looked identical are now distinguishable.

### Added — the source is *whose bars*, and it is now a choice
It was reported after the fact (`data_source`) and never selectable. My first attempt here used
the wrong axis — bar *provenance* (`synthetic` / `broker` / `deployment`) — when what an
operator means by "source" is **which account's feed**: paper, MT5, cTrader. Corrected:

* **Paper · shared series** — the stored series the paper engine trades (unchanged default);
* **an account** — `account_id` reads that account's **own** broker session
  (`account_bundle`), which the whitepaper allows to differ from the shared series. This is
  what "MT5" or "cTrader" means as a source, and the run is labelled with that broker;
* **Synthetic · generated** — produced locally so the run needs no feed.

`account_id` wins over `source` when both are sent, and the run's `data_source` is the label
that actually produced the bars. `broker` remains as an API-level promise (genuine bars or
`409 NO_GENUINE_SOURCE`) for callers that do not name an account.

Verified: the select renders `Paper · shared series` / `CTRADER · CTRADER 1 · demo` /
`Synthetic · generated`; running with the account produced `data_source: ctrader · 300 bars`
read through that account's session; `source: "csv"` is `422`; an unknown account is
`404 ACCOUNT_NOT_FOUND`.

### Verification
* `tests/test_api.py` (+6, 30 total): a synthetic run stays labelled `synthetic` with genuine
  bars in storage; `broker` refuses with `NO_GENUINE_SOURCE` on a synthetic deployment; an
  unknown source is `422`; `deployment` follows the configured provider; an `account_id` is
  routed to the account feed and labelled with that broker (and beats `source`); an unknown
  account is `404 ACCOUNT_NOT_FOUND`.
* `tests/test_strategy_library.py` (+6, 54 total): every registered strategy's `params()`
  carries a config, and for the five new ones the stored keys **exactly** match the declared
  parameters — no missing, no extra. This is the guard that would have caught the empty config
  the moment the strategies were added.
* Browser (CDP) at 1440 and 390: selector with seven options, a `rsi_reversal` run rendered
  with its metrics, the parameters disclosure open showing `rsi_oversold 30 · rsi_overbought 70
  · adx_max 20 · atr_stop_mult 1.5 · reward_risk_target 2 · spread_pips 1 · commission_per_lot
  3.5`, the Strategy column in stored runs, **no horizontal scroll** at either width.
* Full suite: exit 0.

### Data written
A handful of backtest runs were created while verifying (78-79 for the strategy and parameter
work, 86-88 for the data-source choice). They are research artefacts on their own ledger —
`paper_account_modified: false` — and none touched a broker or the paper balance.

---


The page showed the policy, paper consumption and the **global** kill switch. Risk in this
build is enforced *per account* (`/api/accounts/{id}/risk-state`), and nothing on the page said
so: an operator could read **Kill switch: RELEASED** while an account-scope halt blocked that
account, and the registered `CTRADER 1` did not appear at all.

### Added — per-account risk state
For every registered account: the **account-scope halt** (with its reason), the **global halt**,
the combined **`blocked = global OR account`** flag, the engine's state with its pause reason
and last error, and the trading day — or `not started — no running engine` when there is no
day to report. Live: `CTRADER 1 · ctrader · demo · RELEASED · RELEASED · NO · STOPPED · not
started — no running engine`. The kill-switch card now names its scope and points at the table
for the other one.

### Fixed — a hardcoded "1%" in a label that is a setting
The consumption bar read `Open risk vs 1% ceiling` while the ceiling is
`RISK_MAX_OPEN_RISK_PCT`. It now renders the policy value: `Open risk vs 1.00% ceiling ·
$0.00 / $50.00` (1% of $5,000). A changed limit would have left the label lying.

### Fixed — two enforced limits were only in the raw dump
`max_daily_trades` (6) and `max_open_risk_pct` (1.00%) are enforced by the gate and appeared
only in the "Full policy" key/value list. Both are tiles now, in a 10-tile grid that reflows
5-across at `xl` and 3-across from `sm`.

### Fixed — `unknown` daily state with no explanation
With no broker session, "Broker-side daily state" rendered `DAILY unknown` and four dashes per
broker without saying why. It now states that no session is connected, and that an unknown day
blocks a submission exactly as a breach does — which is what the server does
(`a submission would be refused`).

### Fixed — the Full policy rows forced the page sideways at 390
A long key (`max_positions_per_currency`) pushed its value past a 390 px viewport inside a
`flex justify-between`. The rows wrap now.

### Verification
* Browser (CDP, clicking the sidebar) at **1440 and 390**: 10 tiles as listed, the derived
  ceiling label with correct arithmetic, the daily-state explanation (`rather than zero`), and
  the per-account table. **No horizontal scroll** at either width; the only scrolling element
  is the per-account table inside its own container.
* Frontend build clean; full suite green.

### Note
This page still cannot *change* a limit — the API exposes no such route, and the page says so.
The account-scope halt can only be engaged or released from the account's own panel
(`/api/accounts/{id}/risk-halt`), which remains a separate, deliberate action.

---


The switcher listed ledgers from the **execution engine** (`/api/autotrader.accounts`) plus
the read-only cTrader snapshot. With neither session up, the page offered *Paper* and a
locked *Live institutional* card and nothing else — while `CTRADER 1` (cTrader demo,
credentials present, engine **STOPPED**) sat in the account registry, invisible. A deployment
with a registered account looked identical to one with nothing configured, on the page named
Accounts.

### Added — registered accounts in the switcher
The page now reads `/api/accounts` joined to `/api/accounts/engines` and lists any registered
account whose broker has no live session, as a disabled chip carrying the account name, the
`broker · environment`, and the **engine state** (`STOPPED` here), with a title explaining
that there is no balance to display and where a session is opened. Verified live:
`Paper sandbox · cTrader demo (UNVERIFIED) · CTRADER 1 (STOPPED · ctrader · demo · no session)
· MT5 broker (OFFLINE) · Live institutional (LOCKED)`.

### Fixed — a broker appeared twice
With a registered cTrader account and cTrader configured but disconnected, the switcher
showed both `offline: ctrader` ("configured · not connected") and the registry chip. The bare
offline chip is now dropped for any broker that has a registered account, because the registry
entry names the account and its engine — strictly more information in the same space.

### Verification
* `tests/test_accounts_console.py` (+2, 5 total): the page reads both registry endpoints, the
  chip ids are `registry:<account id>`, the engine state is carried, and the duplicate
  exclusion is asserted by name.
* Browser (CDP) at 1440 and 390: five chips as listed above, the paper card intact
  (`$5,000.00 · 0 open · risk budget $12.50`), "no broker balance to display" still honest,
  **no horizontal scroll**, no clipping at 1440.
* Read-only is preserved: the page still calls no mutating endpoint, which its existing test
  asserts by scanning for `api.post/put`, connects, halts, resets and backtests.

---


### Fixed — "ORDERS PERMITTED: DEMO ONLY" on a broker with no session
Both broker cards printed `DEMO ONLY` in a warning tone while the same card said
**Not connected · STANDBY** an inch above. `describeBrokerPermission()` treated *routed* and
*permitted* as independent — its own docstring says so — and ignored the third fact: whether
the adapter has a session at all. It now takes the connection state and answers
`PERMITTED · NO SESSION` when there is nothing to send through. Measured live on both cards.

### Fixed — "Demo verified: no" invented from a field the adapter never sends
The cTrader execution adapter inherits `BrokerAdapter.health()`, which reported a bare state
and nothing else, while MT5 overrides it with a rich one. The card read
`health?.account_verified ? 'yes' : 'no'`, so an absent field became a **claim** — and the
card showed `DISCONNECTED` with no explanation next to an MT5 card that explained itself in
detail.

* `BrokerAdapter.health()` now reports a `detail` for both states, so every adapter that does
  not override it says why it is disconnected.
* The card renders `not reported` for a field the adapter did not send, and
  `n/a (simulator)` when a simulated terminal reports itself verified — a simulator verifying
  its own fake account is not a broker verification.

Verified live: MT5 `Demo verified: n/a (simulator)`, cTrader `Demo verified: not reported`
plus *"no broker session is open: nothing is contacted until one is opened"*.

### Fixed — two buttons that open a broker session, with no statement of what they do
**Sync account** and **Verify market data** are the only actions on this page and they open a
real read-only cTrader session. Both now carry a `title`, and when no session exists the card
says so: every value is `Unavailable` rather than zero, and the balance is never substituted.

### Added — the accounts, which this page did not show at all
Asking "does this show all the accounts and connection status?" answered itself: it showed
connection status well and the accounts not at all. A registered account (`CTRADER 1`,
cTrader demo, credentials present, engine **STOPPED**) was invisible while the card below it
said **Account: Unavailable**, and the registry's `verified` sat unexplained beside the
session's `NOT VERIFIED`.

A **Registered accounts** section now lists every row from `/api/accounts` joined to its
engine from `/api/accounts/engines`: name, masked account id, broker · environment, execution
mode (with "live not authorised" when true), strategy and symbols, registry status,
credential presence, engine state and last activity. Live: `CTRADER 1 · ****6696 · ctrader ·
demo · demo · ema_trend_rsi_adx · verified · present · STOPPED · never`. The header states the
distinction the two words were hiding: registry `verified` means the credentials were
accepted at registration, **not** that a session is open.

Still absent here by design: the five-scope readiness matrix and per-scope blocked reasons
(Command Centre) and the paper account (Trade Terminal / Overview). This page cannot show
more than one account per broker because it reports the adapter's single session snapshot.

### Fixed — "no broker session is open" contradicted the card below it
The detail string I added said no broker session was open, immediately above a cTrader card
reading **CONNECTED · $997.86** — because a read-only *account* session and an *execution*
session are different transports. The wording now says execution, and the cTrader execution
card adds a line when the account session is up without it.

### Verification
* `tests/test_ctrader_execution_transport.py` (+2, 29 total): the real cTrader adapter reports
  "no execution session is open…" when disconnected, and "this adapter holds an execution
  session" when connected — asserted on the adapter that inherits the base implementation.
* Browser (CDP, clicking the sidebar) at 1440 and 390: `PERMITTED · NO SESSION` on both
  broker cards, the two `Demo verified` corrections, the session explanation, tooltips on
  both buttons, routing `HYBRID (MT5 + CTRADER) · DUAL EXECUTION: OFF · LAYER: ENABLED` —
  matching `/api/autotrader/brokers/health` — and no horizontal scroll or clipping.

### Observed, not changed
Editing a file under `app/` restarts the dev server, and the market-data feed's verification
state lives in that process: `/api/market-data/health` went from *"verified, stale bar 918m"*
to *"configured but NOT verified: no genuine trendbars have been fetched yet"*. The page
reported the new state correctly — this is the reload's effect, not a regression.

---


A paper tick returns the feed it read, how old that bar is, the signal, the risk gate's
verdict with its reasons, and any positions it opened **or closed**. The page kept three
fields, enough for a toast, and discarded the rest.

Measured live: pressing **Paper tick** produced the message *"Tick complete: no setup on the
latest closed bar"* — the strategy blamed for a data problem. The tick had actually read a
**901.8-minute-old ctrader bar**, which the page now states plainly as `STALE BAR`.

### Added — a "Last paper tick" card
Feed and provenance (source, symbol, timeframe, bar age, `SIMULATED FEED` / `STALE BAR` /
`FRESH BAR`), the signal the strategy saw, the risk gate's code and reasons, and a count of
what the tick opened and closed. The toast now distinguishes five outcomes instead of three,
and never claims "no setup" when the real answer was a stale bar, a gate refusal or a
closure.

### Fixed
* **The header group did not wrap.** At 390 px it measured 400 px wide and made the whole
  page scroll sideways; the symbol/timeframe selects and both buttons now wrap. Verified: no
  horizontal scroll at 390, zero clipped elements at 1440.
* **"No pending broker orders (nothing is connected)"** printed that claim whenever the list
  was empty, connected or not. It now names the connected brokers, or says none is connected.
* **The page never said which feed the blotter evaluates.** The subtitle states the provider
  and that a bar past the gate's age limit is refused for new entries rather than filled at
  an old price.
* The Refresh button carried a **Pause** icon, which reads as "suspend" on a page whose
  Refresh only re-reads.

### Verification
* `tests/test_paper.py` (+1, 8 total): a tick answers with the feed fields the page reads by
  name (`source`, `is_synthetic`, `stale`, `data_age_minutes`, symbol, timeframe), the gate's
  `display_code` and `reasons`, and an explicit `closed` list.
* Browser (CDP, clicking the sidebar): the tick card renders `STALE BAR · EURUSD H1 · ctrader
  · bar 903.1 min old`, signal none, gate not reached, opened 0, closed 0, and no open paper
  positions — nothing was filled.

### Deliberately unchanged
A tick still runs `_manage_positions` before the gate, so a **close** can be decided on a bar
the gate would refuse as an entry. That is the existing behaviour of the simulator and it is
now visible rather than hidden; changing when exits are allowed is a trading decision, not a
page fix.

---


The live ledger had five `submitted` rows whose every lifecycle event was
`reconciliation · uncertain · BROKER_POSITION_MISSING` — the broker had no position for the
order at all — and the page reported **Uncertain 0**. `summarise()` classified by `status`
alone, and reconciliation never rewrites `status`, so the one state that needs an operator
was invisible. The "orders the broker never confirmed" warning added earlier in this
walkthrough could not fire for exactly the rows it was written for.

### Fixed — uncertainty is derived from the events, not just the status
`reconciliation_disputed()` in `app/execution/events.py` answers one question: can anything
be trusted about this execution's broker state? It is true when the status is
`uncertain`/`timeout`, when any recorded stage outcome is `uncertain`, or when any event's
outcome is. It is used by `summarise()` (uncertain now takes precedence over the status
buckets) and exposed on every row as `disputed`.

Measured on the same data after the change: `uncertain 0 → 4`, `open 5 → 1`, and the page
now opens with "4 orders the broker never confirmed… run Reconcile on Automated Trading
before acting on this history".

### Fixed — 0.00000 was being rendered as a price
The ledger stores `0` for a stop or target it never recorded. The row printed `Stop 0.00000`
beside a real broker order id, which reads as a stop at zero, and `0.00 lots` for an order
with no volume. Both now render as `—`, the same convention the money columns already used
for "not reported".

### Fixed — the status filter offered statuses that cannot occur
The dropdown was hand-written: `accepted`, `pending`, `timeout`, `partially_filled` — none of
which anything emits — while omitting `reserved`, `partial` and `unknown`, which the ledger
(`OPEN_STATUSES`) and `_derived_status` both produce. `partial` also had no tone, so a
partial fill rendered as neutral. The endpoint now returns `status_options`, the distinct
statuses present in the window, computed *before* filtering so the choices do not collapse
to the selection; the dropdown renders that list.

### Fixed — three smaller claims the page was making
* The broker filter said "All connected brokers" while listing 18 cTrader rows with no
  cTrader session — now "All brokers".
* The summary tiles are computed from the shown window, so changing the window changes them;
  the page now says so instead of leaving "Executions 10" to be read as "there are ten".
* `events_durable: false` (an in-memory lifecycle log, lost on restart) was in the payload
  and never shown; it now warns when the log is not durable.

### Verification
* `tests/test_execution_events.py` (+7, 30 total): a `submitted` row with an uncertain
  reconciliation stage counts as uncertain; an uncertain *event* disputes a row with no
  stages; an ordinary submission is not disputed; every row carries the flag and the summary
  agrees with it; the filter options contain only statuses that exist, each option filters to
  rows of exactly that status, and the options do not collapse while a filter is applied.
* Browser (CDP, clicking the sidebar): tiles read 18/0/12/1/1/**4**, the warning renders,
  rows show `SUBMITTED` + `DISPUTED` with dashes for absent stop/target/volume, and the page
  has no horizontal scroll and no clipping at 1440 or 390.

### Not done, deliberately
The five disputed rows and their zero-volume siblings are **stale test data from an earlier
session**, left in the database. This page now reports them honestly; clearing them is a data
decision for you, not something a read-only page should quietly do.

---


Answering "can this page automate the five accounts one by one or simultaneously?" exposed a
real defect, not just a missing feature: `AutotraderCycleRequest` carried no broker, so
`run_cycle` required **exactly one** connected adapter. With two connected, the console's
**Cycle** button was still offered — `controls.cycle` only checked the engine and the opt-in
— and the server answered `BROKER_REQUIRED`. A control offered and then refused is the same
class of fault as a greyed button with no reason, from the other side.

### Added — an explicit cycle target
`POST /api/autotrader/cycle` accepts `broker` (max 16 chars). It selects *which connected
adapter* is evaluated — never a side, price or volume. The page renders a **Cycle target**
selector built from the connected adapters (`mt5 · demo · ****0001`), so the operator picks
the scope and a second connected broker no longer breaks the button.

The cycle's answer is now visible instead of a toast: broker, symbol, timeframe, refusal
code and detail render under the selector. Measured live: `STALE_DATA · mt5 · the newest H1
bar is 872.8 minutes old, above the 180-minute limit` — previously the page said "Cycle
evaluated" for a refusal and the reason never appeared.

### Fixed while wiring it
* `controls.cycle` and `controls.ticket` now also require at least one **connected** adapter:
  an engine whose sessions all dropped has no scope for a selector to target, and offering
  Cycle there only produced `BROKER_NOT_CONNECTED`. The reason says so.
* Refusals after the broker is resolved (`SYNTHETIC_DATA`, `STALE_DATA`,
  `INSUFFICIENT_HISTORY`) now name the broker they came from.
* The last cycle's answer is cleared by any other action and hidden while nothing is
  connected — it described a session that may no longer exist.
* A `connected` parameter I added to `_control_reasons` was shadowed by a local of the same
  name, so `connected=False` was silently ignored. Caught by the test written for that
  branch, not by inspection.

### Verification
* `tests/test_autotrader_api.py` (+4, 33 total): a targeted cycle returns its broker in the
  refusal; a broker the routing did not build is refused `BROKER_NOT_CONFIGURED`; with
  **two** adapters configured an untargeted cycle still refuses `BROKER_REQUIRED` while a
  targeted one gets past it (this test now proves the claim previously made from reading the
  code); the no-connected-adapter reason covers both cycle and ticket.
* Browser (CDP): disconnected → no selector and Cycle disabled with "no scope to evaluate";
  Connect → `mt5 · demo · ****0001` selected; Cycle → inline `STALE_DATA` with the bar-age
  detail; Disconnect → selector gone, no stale answer left behind. The mt5 adapter is the
  simulator, and the cycle refused before any order existed.
* Full suite: 1,308 tests, exit 0.

### Still true after this change
A cycle targets **one** scope at a time. Simultaneous submission to both demos is
`HYBRID_DUAL_EXECUTION=true` (one signal, two brokers), and the scheduler still drives a
single broker per tick — iterating the ready scopes is the separate option 2.

---


The page is called **Automated Trading** and showed only manual buttons. The scheduler —
whether it is running, when it last evaluated a bar, why it did not trade, how many cycles
it has failed — was all in `/api/status` and none of it was rendered. Measured live: the
loop was on a 60 s clock with 0 failures while the page said nothing about it, so "is this
trading by itself?" was unanswerable from the one page that answers for automation.

### Added — an Automation loop card
Renders `status.automation` (already polled by the shell, so no extra request): RUNNING /
NOT RUNNING / MANUAL ONLY, the interval, cycles **this process**, failures, last cycle age,
last outcome, orders from the last cycle, and the readiness sentence. Below it, the scopes
that are **ready to trade** and those that are **blocked, with a reason** per scope
(`ctrader_demo — no broker session`, `mt5_live — live trading is locked`), plus the
"Cannot trade yet because" reasons. When `AUTOTRADE_SCHEDULER_ENABLED` is false the card
says so in words: nothing is evaluated until Cycle is pressed.

Two labels are deliberately literal: **Cycles this process** (the counter lives on the
scheduler object and resets with the process — "Cycles run: 1" beside a healthy loop read
as "it only just started") and **Simulated adapters: 1 of 2** (the old tile was
`SIMULATED ONLY: NO`, which reads as "this is real trading" when it means one adapter,
cTrader in demo, can reach a broker's own demo book).

### Fixed — six disabled buttons, one tooltip, and that tooltip was a guess
`controls` is a map of booleans: enough to grey a button out, not enough to explain it. The
only tooltip said "Disabled: CTRADER_DEMO_AUTOTRADE_ENABLED is off **or** no broker is
connected" — two possibilities offered instead of the answer, and the deployment had the
opt-in on.

`GET /api/autotrader` now returns `control_reasons`: one entry per disabled control,
naming the first unmet precondition, derived from the same values that set the flags so the
two cannot disagree. The page puts each reason on the button (`title`) and lists them
visibly under the actions, grouped by reason, so the six unconnected controls read as one
sentence rather than six.

### Verification
* `tests/test_autotrader_api.py` (+7, 29 total): every disabled control has a reason and no
  enabled one has (the invariant that keeps the two in step); the connect reason names
  `EXECUTION_LAYER_ENABLED` when the layer is off; an unconnected deployment is told to
  press Connect for all six; the cycle reason names
  `CTRADER_DEMO_AUTOTRADE_ENABLED` when connected and never hedges with " or "; the halt
  and release reasons follow the switch; there is never a manual entry control and it says
  why.
* Browser (CDP, clicking the real sidebar): the loop card renders RUNNING with 5 cycles /
  0 failures / last outcome `STALE_DATA`, ready `mt5_demo`, blocked `ctrader_demo`,
  `ctrader_live`, `mt5_live`; with nothing connected the grouped reason list renders
  `disconnect, protect, reconcile, close, cycle, ticket — no broker adapter is connected —
  press Connect first`.
* No horizontal page scroll at 390/768/1024/1440; the only elements that scroll are the
  execution-ledger table inside its own `overflow-x-auto` container.
* Console smoke test passes, including `#automation` as a deep link.

### Observed, not changed
Running the test suite writes bytecode under `app/`, which makes a `--reload` dev server
restart and drop its in-process broker engine — so a connected demo session disappears
after a test run. That is development tooling, not product behaviour: the reloader treats
`app/__pycache__` as a source change.

---

## [Unreleased] — The five strategies the console called "not implemented", implemented

The Strategy Center carried a roadmap of five concepts marked **NOT IMPLEMENTED**, each
with a reason: "no implementation or tests in this repository", "requires a session
calendar the backend does not model yet", "scoring exists; it is not an execution path",
"no regime classifier in the codebase". They are now registered strategies, and the
roadmap section is gone.

### Added — five strategies, each a different rule
`rsi_reversal` (mean reversion: RSI reclaims an extreme while ADX is *below* a ceiling, so
the extreme is exhaustion rather than continuation), `macd_momentum` (histogram zero-cross
on the trend side of the slow EMA — fires while both averages keep their order, which
`ema_cross` cannot see), `breakout` (bandwidth in the tightest quantile of its own recent
distribution, then a close beyond the prior N-bar high/low; the level excludes the current
bar, or "close above the highest high" is true by construction), `multi_confirmation`
(trend, momentum and strength must each agree in **two** independent readings), and
`hybrid_regime` (ADX picks the rule: trending follows the EMA stack, ranging fades an RSI
extreme — both branches exist and the signal states which one fired).

Each has its own config dataclass with validation, its own `StrategySpec` with bounds, and
its own tests.

### Fixed — the trending branch was a state test, not an entry
`hybrid_regime`'s trending branch originally required only "price above the fast EMA",
which is true on almost every bar of a trend: it fired on **38%** of bars, against **0.3%**
for `ema_trend_rsi_adx`. That is a rule re-stating the same opinion every bar, and it would
have flooded the engine, the signal list and the risk gate. It now requires a fresh reclaim
(prior close at or below the fast EMA, this close above), and
`test_no_strategy_signals_on_most_bars` guards every strategy at under 10%.

### Fixed — two hand-written lists of strategies that had gone stale
* `STRATEGIES` in `app/strategies/__init__.py` was a two-entry literal "kept for callers
  that imported the old mapping". The research API rendered `sorted(STRATEGIES)` as
  `strategy_options`, so the analysis picker offered two of the seven buildable strategies.
  It now derives from the registry (`strategy_classes()`).
* The account form's Strategy field was **free text** defaulting to `ema_trend` — the same
  key the registry has never known, one layer above the column default fixed earlier. An
  account created from the untouched form could not start. It is now a select populated
  from `/api/accounts/options`, which serves the registry's keys and its default; the
  config scope panel no longer seats a strategy scope on `ema_trend` either.

### Fixed — migration 0017 could not run at all
`op.alter_column(...)` on SQLite raised `near "ALTER": syntax error`, so
`alembic upgrade head` failed at `0016 -> 0017` on every SQLite database. It now uses
`batch_alter_table`, which rebuilds on SQLite and issues a plain `ALTER` on Postgres. The
migration test also no longer pins the head revision to a literal — it compares against the
newest script in `migrations/versions`, so adding a revision cannot make it fail for the
wrong reason.

### Verification
* `tests/test_strategy_library.py` (48): registration and buildability for all five;
  determinism (identical `to_dict()` across two builds); **no look-ahead** (truncating 120
  bars leaves every earlier signal identical); stops and targets on the correct side of
  entry; each rule's own condition holding on the bars it fires on; the ADX ceiling
  silencing `rsi_reversal`; the breakout level excluding the current bar; both hybrid
  branches reachable (13 trending, 6 ranging on a 1,600-bar sample); the under-10% signal
  rate guard; seven configuration refusals; and the two list defects above.
* Config drift guard `tests/test_strategy_config_sync.py` (12) passes with **nine new**
  `StrategySettings` fields (`rsi_oversold`, `rsi_overbought`, `adx_max`, `macd_fast`,
  `macd_slow`, `macd_signal`, `breakout_lookback`, `squeeze_lookback`, `squeeze_quantile`),
  plus cross-field rules the strategies themselves enforce.
* All seven build through the engine path (`build_strategy(key=..., values={})`) and all
  seven sweep end-to-end with grids derived from their own declarations, producing trades
  on the same 1,500-bar sample.
* `GET /api/strategies` returns 7; `GET /api/accounts/options` returns the same 7 keys;
  `GET /api/meta`'s `strategy` now reads `DEFAULT_STRATEGY_KEY` instead of a fourth literal.
* Frontend build clean; console smoke test passes with the roadmap section removed.

---

## [Unreleased] — Strategy Center: read from the registry, and a stored key that could never start

### Fixed — a strategy key no registry knew
`TradingAccount.strategy_key` and `TradingEngineRecord.strategy_key` defaulted to the
placeholder **`ema_trend`**, which the registry has never known (`ema_trend_rsi_adx`,
`ema_cross`). Nothing reads the value until an engine is built, and then it raises
`StrategyError: no strategy is registered as 'ema_trend'` — so the one registered engine in
this deployment could not have started. Verified: `get_strategy('ema_trend')` raises; the
live engine row carried it.

- The column default is now the registered default, on both tables.
- `normalise_strategy_keys()` runs on every boot (the same idempotent pattern as the
  foreign-key repair): the known placeholder is rewritten, any **other** unknown key is
  logged as an error and left alone — guessing which strategy an operator meant is worse
  than saying the key is wrong.
- `migrations/versions/0017_normalise_strategy_keys.py` does the same for Alembic-managed
  databases and moves the server default.
- `tests/test_strategy_keys.py` (6): the column default is a registered strategy *and*
  builds; the placeholder is rewritten; a registered key is untouched; an unknown key is
  reported, not guessed; the repair is idempotent.

Live proof: the running engine's `strategy_key` changed from `ema_trend` to
`ema_trend_rsi_adx` on the next boot.

### Fixed — the page described one strategy from memory
It said **"One deterministic strategy is implemented"** with a "1 IMPLEMENTED" badge and
parameters typed into the file. The registry serves **two**. The page now reads it:

- every registered strategy with its name, key, version, tags, supported timeframes,
  required history and input columns;
- **every parameter it declares** — label, name, kind, declared default, bounds and step;
- the **active runtime value** beside each default, amber when they differ, so "the
  strategy says 50, the runtime holds 50" is checkable rather than assumed;
- **which account's engine uses which strategy**, and its state (`in use by CTRADER 1
  (STOPPED)`);
- a red callout if any engine names a key the registry does not have — the defect above,
  made impossible to miss.

Concepts that are not implemented remain, retitled as a roadmap with the statement that the
registry is the source of truth: a strategy exists when it is registered, tested and
buildable — not when a card says so.

Suite: 1,242 → **1,248 passing**.

---

## [Unreleased] — Trading Signals: the Blocked filter worked on nothing

### Fixed
- **The `BLOCKED` filter matched nothing.** The chips compared `display_code` to the
  filter word, but `display_code` is *the first failing rule* (`STALE_DATA`,
  `MAX_OPEN_RISK`, …) — a persisted row's `status` is what holds `APPROVED`/`BLOCKED`.
  Choosing "Blocked" showed an empty table while blocked signals existed. The filter now
  uses `status`, and each chip carries its count (`All 2 · Approved 1 · Blocked 1`).
  Verified by inserting two temporary rows, clicking Blocked, seeing the `STALE_DATA` row
  appear, then deleting the rows.
- **"Inspect chart" did not exist on this page** — the inspector showed a signal but there
  was no way to open its market. It now navigates with `{ symbol, timeframe }`, and
  "Show only this pair" applies the same pair to the filter and scan controls.
- **The list never refreshed.** Signals arrive when a scan runs or an engine evaluates;
  a page that loads once shows a stale decision table. It now re-reads every 10 s.
- **"Scan all symbols" ignored the symbol filter** — it always scanned the watchlist. With
  a symbol selected it now scans that symbol.
- **The empty state lied after a scan.** A scan of seven symbols stored zero rows (no
  setup qualified) and the table still said "No signals stored yet. Run a scan" — advice
  that had just been followed. It now distinguishes three cases: no rows at all, no rows
  matching the filter, and a scan that produced `NO_SIGNAL` for every symbol.
- Both tables carry a minimum width, so they scroll inside their card instead of crushing
  on a phone.

### Stated
One line under the filters: every row is an account-agnostic research decision — the gate
sizes it against the **paper** account, and engines apply these per account at cycle time,
so a signal here is not an order on any of the five scopes.

Suite: **1,242 passing**, smoke green.

---

## [Unreleased] — real live quotes: a read-only session, and the truth about it

### The question that started it
*"When we say live market is it real live?"* It was not: the board showed the newest
**stored** bar close. Two reasons, both checked — the API had no quote endpoint at all
(the only spot subscription lived inside the cTrader execution transport, unexposed), and
the market was closed, so even a perfect feed would show Friday's close. Option C was
chosen: build a real quote path.

### Added — a quote feed that cannot trade
- `app/market_data/quotes.py` — `QuoteService` opens **one** cTrader session with
  `read_only=True`, subscribes spots, and keeps the newest `bid`/`ask` per symbol in
  memory with its age. One thread, explicit start/stop, per-symbol failure isolation (one
  symbol without a tick does not kill the feed for the others).
- `app/api/routes_quotes.py` — `GET /api/quotes`, `POST /api/quotes/start`,
  `POST /api/quotes/stop`. Start is a POST because opening a broker session is an action,
  not a side effect of loading a page.
- **The read-only guarantee is structural, not a convention**: `CTraderWebSocketExecutionBackend`
  gained `read_only=True`, which skips the `CTRADER_EXECUTION_ENABLED` requirement (reading
  prices must not require permission to trade) and makes `send_new_order`,
  `amend_stop_take_profit`, `close_position` and `cancel_order` raise. A future caller
  cannot trade through this session even by mistake.

### The page now says which number it is
- Badge flips to **`LIVE QUOTES`** while the feed runs, and back to `BAR CLOSES · NOT LIVE`
  when it stops.
- Price column shows a two-sided `bid / ask` when the feed has priced that symbol, and a
  `bar close` label when it has not — never one number pretending to be the other.
- New columns: **spread** (in pips, 0.01 for JPY pairs) and **tick age**, amber past 15 s.
  The row badge is `BAR STALE` — distinct from a stale tick, because they are different
  facts and both were previously called "STALE".

### Verified against the live broker
```
POST /api/quotes/start  (7 symbols)   → running: true
GET  /api/quotes                      → connected: true, count: 7, stale: 0
  EURUSD 1.08271 / 1.08277 · GBPUSD 1.29878 / 1.29890 · USDJPY 160.696 / 160.733
  AUDUSD 0.65839 / 0.65843 · USDCHF 0.85258 / 0.85272 · USDCAD 1.42332 / 1.42369
  NZDUSD 0.53793 / 0.53800
```
The board showed `LIVE QUOTES`, bid/ask per row, spreads from 0.4 to 3.7 pips, and — with
the market closed on a Saturday — tick ages climbing and flagged amber rather than being
presented as fresh. Stopping the feed returns the page to bar closes.

### Tests
`tests/test_quotes.py` (6, no network): bid/ask recorded with age and spread; a quote goes
stale past the threshold; one failing symbol does not stop the others and the reason is
reported; stop closes the session and is idempotent; a session that cannot open reports
its code; the read path never calls an order method.

Suite: 1,236 → **1,242 passing**.

---

## [Unreleased] — "Live market" says what it is: not live

### The question
*"When we say live market is it real live?"* No. The page showed the newest **stored H1
bar close**, re-read every 30 seconds. The body was honest (`INDICATIVE`, "newest stored
close", the bid/ask note) but the title and the timer implied a liveness the system does
not have.

Two independent reasons, verified rather than assumed:

1. **The market is closed.** Last bar `2026-12-04 21:00Z` against a clock at
   `2026-12-05 09:38Z` — Friday's close, on a Saturday. A perfect live feed would show the
   same number today.
2. **There is no quote path in the API.** The only real spot data in the codebase is
   `ctrader_execution_transport._spots` — `{bid, ask, at}` filled by
   `PROTO_OA_SUBSCRIBE_SPOTS_REQ` — and it is execution-scoped, in-memory, and exposed by
   no endpoint. The console cannot read a live bid/ask today at all.

### Fixed
- Badge is now **`BAR CLOSES · NOT LIVE`** instead of `INDICATIVE`, and the first line
  under the title states it: *"Not a live quote stream. These are the newest **stored** H1
  bar closes for each symbol, re-read every 30 s. No bid, no ask, no ticks — the API has
  no quote endpoint, and an open broker session is not enough on its own."*
- Per-row `STALE` badges and the all-stale banner make a dead feed impossible to mistake
  for a quiet one.

### What real live would take
A read-only `/api/quotes` exposing the transport's spot cache (small, but only valid while
that transport is open), or a standalone quote session subscribing spots independently;
then an SSE/WebSocket channel or 1-second polling; and an open session. That is a feature
with a broker dependency, not a label — and it is worth doing only when the market is open,
or the page will look broken every weekend for reasons that are not failures.

Suite: **1,236 passing**, smoke green.

---

## [Unreleased] — Live Market: a board that moves, and says when the feed is dead

### Fixed
- **"Inspect" dropped the symbol.** The button called `navigate('intelligence')` with no
  context, so inspecting AUDUSD opened the page's default symbol. It now passes
  `{ symbol, timeframe }` — the same cross-page handoff the Signals page already uses.
- **A page called "live" never refreshed.** It loaded once per click. It now polls every
  30 s (pausable), and states `refreshing every 30s` / `paused` plus when it last
  looked — because polling a bar feed makes a new bar visible, it does not make the page
  a tick stream.
- **The 10-column table had no minimum width**, so it crushed on a phone instead of
  scrolling within its card.
- **A dead feed looked like a live one.** Every row said `12.6 h` in the age column and
  nothing else did. The server's own verdict is now carried per row (`STALE` badge) and
  the board states it once when it matters: *"Every symbol on this board is stale — either
  the market is closed or the feed has stopped: nothing here would pass the risk gate's
  staleness check."* A partial staleness names the symbols affected.

### Added
- **A 24-bar sparkline per symbol.** Deterministic inline SVG from the same closes the
  table shows — no charting dependency, no interpolated points.
- **Movers first.** Rows are ordered by absolute change, and a "Top mover" tile names it,
  because the question a market board answers is "what is moving", not "what starts
  with A".

### Stated, not implied
The board carries one line — *"one feed for all five account scopes — a market board, not
a per-account quote sheet"* — and keeps the bid/ask note: spread needs a broker quote, and
the API serves bar closes. A per-account quote board would need a quote endpoint on each
adapter; inventing a two-sided price would be worse than the gap.

### Verified
7 rows and 7 sparklines at 1440 and 390; the table scrolls inside its card on a phone
while the page itself does not; movers ordering confirmed (AUDUSD −0.58% first); no
console errors at either width.

---

## [Unreleased] — all account types in the source picker, then the shared series

### Changed
The picker now lists **every account type the console tracks, in the operator's order,
with the shared series last**:

```
Where should these numbers come from?
 ·  MT5 demo          no MT5 account registered
                      Register a MT5 demo account (Settings → Account registry) to read its bars.
 ·  MT5 live          no live session in this build
                      This build has no live execution path and the adapters refuse a live account.
 ○  cTrader demo      through CTRADER 1 · its own session
 ·  cTrader live      no live session in this build
 ○  Paper             the ledger fills against the shared series, so these are those bars
 ●  Shared series     the stored series · no broker session

Shared provider is ctrader                              [Settings → Market data]
```

- **Demo and live are separate entries.** They share a venue but not a session: only a
  registered account has one, and a live scope is refused by policy — so the entry
  states that instead of being folded into the broker.
- A live scope stays unavailable **even if an account were registered**: every adapter
  refuses a live account, so offering it would promise bars that cannot arrive.
- `paper` and `shared` fetch the same bars — the ledger fills against the shared series
  — and the notes say so, because they mean different things even when the numbers match.

### Fixed while wiring it
- A leftover `feedScopes` reference in the card's badge crashed the page **only after a
  broker source was selected** — the non-interactive smoke test renders without
  selecting anything, so it passed. The interactive probe caught it; the badge now reads
  from `feedSources` and reports `ACCOUNT FEED · cTrader demo`.
- `accountId` is derived from the selected source *before* the queries that depend on
  it. Declaring it later was a temporal dead zone (third time in this page's history —
  the smoke test caught two of those, this probe the third).

Suite: **1,236 passing**, smoke green, no console errors with a broker source selected.

---

## [Unreleased] — one question in the source dialog, not two

### Why it was confusing
The dialog asked two overlapping questions at once: *whose* bars (shared series vs one
account) **and** *which provider* the shared series uses — the second labelled "applies
to every scope", which directly contradicts the first. An operator with five scopes had
to hold two axes in their head to answer "where do these numbers come from?".

### Changed
- One axis, one list:
  ```
  Where should these numbers come from?
  ● Shared stored series · ctrader     One stored series. Every scope without its own subscription reads it.
  ○ cTrader demo                       Its own broker session — may show different prices from the shared series.

  NOT A SOURCE
    Paper account — reads the shared series
    cTrader live — refused by policy
    MT5 demo — not registered
    MT5 live — refused by policy

  Shared provider is ctrader                          [Settings → Market data]
  ```
- **The provider is no longer editable here.** It is a deployment setting; the dialog
  reports its current value and links to Settings → Market data. That removes the
  write path, the two "Apply" affordances, and the `operator override` badge that
  appeared beside a value the operator had not just set.
- Scopes that cannot serve bars are one line each under *not a source* instead of a
  disabled card with a paragraph. The trigger reads `shared · ctrader · change`, or the
  account's name when one is selected.

Suite: **1,236 passing**, smoke green.

---

## [Unreleased] — Market Intelligence, cut back to the intelligence

### The honest audit
Asked whether the recent work was necessary, the answer is mostly no. Of what was added
to this page, one thing is intelligence — the strategy's own verdict, with the evidence
factors, their contributions and the blockers that stopped it — and the rest was
plumbing: a provider dialog, a per-account feed picker, a five-scope coverage table that
duplicated the Command Centre, and fourteen stat tiles that pushed the reasoning off the
first screen. Configuration is not analysis.

### Changed
- **The page opens on the verdict.** "What the strategy concludes" now sits directly
  under the data-freshness warning, above the chart: setup, gate verdict, execution,
  blockers, and the evidence table with each factor's direction, contribution and reason.
- **The reference material is behind one disclosure.** The fourteen tiles, the
  deterministic-facts card (levels basis, DI±, StochRSI, data quality, gap model) are
  collapsed under *"All indicators, levels and data quality"*. Nothing was deleted —
  it is one click away instead of in the way. Visible text at rest fell from 2,834 to
  1,295 characters.
- **The five-scope coverage table left this page.** It answers "who can act on this
  pair", which the Command Centre already answers with an account-scoped engine matrix;
  keeping a second copy here duplicated state and buried the verdict.
- The verdict's stale-data warning is now one line instead of a boxed paragraph: the
  page already warns about staleness above, so the duplicate was competing with the
  evidence for attention.

### Kept, deliberately
The source control stays as a single line (`source ctrader · change`) because the value
it shows is the provenance of every number on the page, and per-account bars are real —
but the capability behind it is now one button and one API parameter, not a panel. If it
should go entirely, it is one element and one test file away.

Suite: **1,236 passing**, smoke green.

---

## [Unreleased] — the picker lists all five scopes, and says what each needs

### Fixed
- **Four of the five scopes were missing from the source picker.** It listed only
  registered accounts, so a five-account console offered one choice plus the shared
  series. All five now appear, each with its own state and reason:
  - *Paper account* — `internal ledger · the shared series is its feed` (disabled: it
    has no broker of its own, which is not a gap);
  - *cTrader demo* — selectable, read through its own session;
  - *cTrader live* / *MT5 live* — disabled, `refused by policy`, with the reason
    (no live execution path in this build, every adapter refuses a live account);
  - *MT5 demo* — disabled, `no registered account`, with the way to enable it
    (Settings → Account registry, linked from the dialog).
- **A selection bug**: every scope without a session carried `accountId: null`, the
  same as the shared series, so four disabled rows rendered as *selected*. Selection is
  now decided per entry, not per id.
- **A temporal-dead-zone crash I introduced** while wiring it: `feedScopes` read
  `coverage` before it was declared, which blanked the page. `npm run smoke` caught it
  before a screenshot did, which is exactly what that guard is for.

### The fallback, stated
A scope with no broker session reads the shared series — that is its feed, not a
missing feature. The dialog says so, the page keeps the shared series selectable for
every scope, and the account mode remains opt-in.

Suite: **1,236 passing** (unchanged — frontend only).

---

## [Unreleased] — whose bars: the source picker is per account now

### The correction
The dialog said *"One feed serves every account scope"*. That was true of the code and
wrong about the platform: the whitepaper has each engine owning its own market-data
subscription, and `GET /api/accounts/{id}/candles` has always read bars through an
account's own session. The console has five scopes and could only ever analyse one
shared series. Both halves are fixed.

### Added
- **Per-account analysis.** `GET /api/analysis/indicators` and `POST /api/analysis/scan`
  take `account_id`; bars are read through that account's broker session and the
  **same** pipeline runs — indicators, levels, quality and freshness come from the same
  helpers as the shared series, so there is exactly one implementation of the maths.
- **The source picker lists both kinds**: the shared stored series (default) and one
  entry per registered account, each labelled with its broker and environment. Only a
  registered account has a session to read through, and the dialog says so.
- **The bundle carries the account.** `MarketDataBundle.account_id` is reported in
  `meta()`, with `synced=False` (fetched now, not stored) and `provider_verified=None`
  — a session answering is not the deployment provider being verified, so the page says
  `FEED NOT ASSERTED` instead of accusing the feed of being unverified.
- In account mode the page states it plainly: *"These are this account's own bars,
  fetched through its broker session for this page. Nothing was placed. Another account
  holds its own subscription and may see different prices, so this is not the shared
  series and not a scope-wide truth."* The "shared feed" sentence is now only shown
  when it is true, as is "served from stored bars".

### Fixed on the way
- `AccountSessionService()` owns its own database session; the feed module was passing
  one to it, which surfaced as a 500 (`TypeError`) on the first live call and is now
  covered by the success-path tests.

### Tests
`tests/test_account_feed.py` (6): the bundle names its account, quality comes from the
shared helper, an account without a session reports the reason (not an empty chart), an
empty response is an error, unusable candles are named against the account, and the
frame is normalised (sorted, de-duplicated, stamped) like any other.

Suite: 1,230 → **1,236 passing**.

### Verified live
`?account_id=…` returns `account_id` in the payload with `synced:false` and
`provider_verified:null`; the picker switches the card to `ACCOUNT FEED · CTRADER 1`
and back to `SHARED SERIES`, with no console errors. On this deployment the numbers
match the shared series — both are cTrader — which is the honest outcome; the
distinction will show on an MT5 account, whose bars come from a different venue.

---

## [Unreleased] — Market-data source: read it, and change it

### Added
- **The source line on Market Intelligence is now a control.** It was a read-only
  string (`source ctrader · provider ctrader`); a provider is a setting, so "what is
  it?" and "change it" now live in the same place. The dialog lists the options the
  **server's schema** offers, marks the value as `deployment default` or
  `operator override`, and applies through the same configuration registry the
  Settings page uses — merged, validated, audited with old and new values, and
  answered with what still needs a restart or reconnect.
- Applying does not restart anything: engines already running keep the provider they
  started with, and the response's pending lists are shown rather than paraphrased.
- An option is offered only when the facts that gate it are true (`ctrader` needs API
  approval **and** credentials in the environment); when it is not, the reason shown
  is the server's own words, not a guess.

### Fixed — found by using it
- **`useApi(..., { enabled })` never fetched when it became enabled.** `enabled` gated
  execution but was absent from the effect's dependency list, so a query that starts
  disabled — a dialog opening, an operator pressing "Evaluate" — stayed empty forever
  and the caller rendered its loading state indefinitely. The source dialog was
  permanently blank because of it. `enabled` is now part of the dependency list.
- **Resetting a settings section switched the feed to generated bars.** `reset_section`
  set the section to the schema's placeholder values, and `market_data.provider`'s
  placeholder is `synthetic` — so "reset" on a ctrader deployment silently moved every
  account scope onto simulated data. Worse, `_apply` writes runtime values back onto
  the live `Settings` object, so the "deployment default" then also read back as
  synthetic and a restart no longer recovered it. The deployment's own values are now
  captured at construction, `load()` seeds from that snapshot, and a reset re-seeds
  from it: reset removes an override instead of imposing a placeholder.
- `tests/test_runtime_reset.py` (4 tests) pins this: a reset keeps the deployment
  provider and instrument defaults, still clears pure-policy fields, and the baseline
  does not follow an applied override.

### Verified live, not just in tests
On the running console: switching to `synthetic` applied at version 16 and the page
re-fetched (`source synthetic` in the price-action card); switching back restored
`ctrader`; the audit trail recorded each change with old and new values. The reset
defect was reproduced first (`reset → synthetic`), then fixed and re-proved
(`override synthetic → reset → ctrader`, feed back on `ctrader`, `overridden: false`).

---

## [Unreleased] — Market Intelligence: the verdict, the evidence, and who can act

### Added — the two panels the page was missing
- **"What the strategy concludes"** runs the same scan a scheduled cycle runs
  (`POST /api/analysis/scan`) and shows what no other page showed on one screen: the
  setup (LONG/SHORT/HOLD, with confidence labelled ordinal rather than probability),
  the risk gate's verdict and its reasons, the blockers that stopped it, and the full
  evidence table — each factor's direction, contribution and a one-line reason
  ("EMA50 is below EMA200 by 4.67 ATR", "3/3 EMA pairs stacked down"). The footer
  repeats the server's own `execution: NONE`, and a stale bar is called out with the
  age that would make a live cycle refuse it as `STALE_DATA`.
- **The scan is explicit, never automatic.** It persists one signal row per
  evaluation, so it runs when the operator asks and the button says so. Nothing on
  this page can approve or place anything.
- **"Who can act on {symbol} {timeframe}"** answers the five-account question this page
  can honestly answer: for each of the five scopes, the engine's state, whether it
  *watches this pair*, what it is configured for, and the readiness reason from
  `/api/status`. Summary chips read "1 of 5 watching · 0 ready · 0 engine running" on
  this deployment. No engine on the pair, an engine ignoring the pair, and an engine
  that is merely stopped are three different facts and are shown as three.
- **A 40-bar chart window**, for a phone that cannot read 80 candles in 332 px.

### Fixed
- **Paired stat values wrapped mid-number.** `EMA 20 / 50`, `MACD / signal` and
  `BB upper / lower` render two numbers in one tile; the string broke after the slash,
  so `1.08231 /` and `1.08274` read as two unrelated figures. `StatTile` now drops a
  full type step for values longer than twelve characters — measured: 17 characters of
  mono text needs ~143 px and a tile in the six-column layout offers ~155 px, so a
  conditional step (`text-sm sm:text-base`) still wrapped at 16 px and was not enough.
  Shared component, so every page with a paired tile benefits.
- **The chart hint assumed a mouse.** "hover the bars to inspect" is advice a phone
  cannot follow; it now reads "hover or tap a bar to inspect". A `sm:` breakpoint split
  was tried first and rejected — it cannot tell a phone from a touch tablet.
- **A defect in my own first version of the coverage panel**, caught by reading the
  rendered rows: I took `symbols`/`timeframes` from the account items, which do not
  carry them, so a registered engine that watches EURUSD H1 was reported as
  "not this pair". The panel now reads engine data from `engines.items` and matches on
  broker + environment.

### Why there is still no per-account price feed
Market data has no account dimension in this build: `/api/analysis/indicators` takes
symbol, timeframe and limit and reports `source: ctrader` for the whole deployment. An
account *selector* here would be a lie with a dropdown on it, so the page states the
shared scope instead — and then answers the account question with facts that do exist:
which engines watch this pair and which scopes are ready.

### Verified in the browser
390 / 768 / 1024 / 1440 px: no horizontal page scroll, six cards each 366 px wide at
390, four tiles reflowing 2×2, evidence rows stacking to labelled pairs. Both panels
were driven end-to-end in headless Chrome: the coverage panel reports five scopes and
"1 of 5 watching"; clicking Evaluate returned `HOLD`, `NO_SIGNAL`, four blockers and
eight evidence factors with no console errors at either width.

---

## [Unreleased] — Command Centre: all five scopes, and a layout that survives a phone

### Fixed
- **Four of the five account scopes were missing.** The page rendered only accounts
  with a registry row, so on this deployment it showed one row and a tile reading
  "Accounts 1" while the console tracks five scopes. The engine table is now an
  account matrix over the console's five scopes — paper, and demo and live for each
  broker — whether or not an engine is registered. Registry data is merged in, not
  replaced: the account's own name, engine state, ticks, orders, heartbeat and risk
  are all still there, and a scope with no registry row says
  `NO ACCOUNT` instead of vanishing.
- **The page never said *why* an account cannot trade.** A new `readiness` column
  reads `/api/status` rather than being inferred: `NO SESSION`,
  `LIVE TRADING LOCKED` (neutral — that is this build's posture, not a fault),
  `LEDGER ONLY` for paper, `READY` when the server says so. The reason is in the
  badge's tooltip.
- **The engines table crushed to 332 px on a phone.** Six columns were compressed
  instead of scrolling, so labels collided. The matrix now reflows: below `xl` each
  cell carries its own label in a two-column definition grid; at `xl` and above it is
  a seven-column table with a header row. No horizontal scrolling at any width, and
  no duplicated markup between the two forms.
- **The account matrix was 7/12 wide and truncated its own sub-lines** at 1440. It
  now spans the row; the realised-P&L chart moved beside the order ledger (both are
  realised money) and the activity feed is full width instead of a narrow column.
- **The order ledger table had no minimum width** — seven columns compressed into a
  phone's width. It now has `min-w-[620px]` inside its scroll container, the same
  pattern as the Overview table.
- **The inline P&L chart was another unnamed focusable `role="application"`.** It is
  now a labelled image (`role="img"`, "Realised P&L by day over the last 30 days")
  and out of the tab order, matching the shared charts.
- Removed `EngineRow`, dead once the matrix replaced the table it rendered.

### Verified in the browser at four widths
390, 768, 1024 and 1440 px: five rows in every case, **zero clipped elements**, no
horizontal page scroll, nothing wider than the viewport, and the breakpoint behaves
(30 inline labels visible at 1024, none at 1440 where the header row takes over).
Suite: unchanged at **1,226 passing**.

---

## [Unreleased] — the console opens on Overview, and navigation is addressable

### Changed
- **Overview is the home page and the first sidebar entry.** Command Centre keeps its
  full snapshot, one click below. The landing page was the Command Centre because it
  was built first, not because "what is every knob set to?" is a better first question
  than "where do I stand?".
- `DEFAULT_PAGE` is derived from `NAV_ITEMS[0]`, so the home page and the top of the
  sidebar cannot disagree — they are the same declaration.
- The "MG" logo badge is now a button that returns to the home page.

### Fixed
- **Navigation is recorded in the URL hash, which makes deep links and Back work.**
  The console has no router, so `page` was React state and nothing else: every reload
  reset to the first page, the browser's Back button left the app entirely, and the
  manifest's `/app/#risk` shortcut silently opened the home page instead. The hash is
  now the source of truth for which page is shown (`#overview`, `#risk`, …), an unknown
  or empty hash falls back home and normalises the address bar, and an unknown page
  name can no longer render a blank panel.
- **The `#risk` PWA shortcut was dead.** It shipped in the manifest (and was advertised
  in `docs/MOBILE_APP.md`) while no code read the fragment. It now opens Risk Management.
- The header bell and settings buttons, and the mobile drawer, changed `page` directly
  and left a stale cross-page `focus` payload behind; they go through `navigate()` so
  navigation always clears context.
- The manifest's shortcut named "Command Centre" pointed at `/app/` — the home URL — so
  it opened whatever the home page happened to be. It now names its own fragment, and
  an "Overview" shortcut opens `/app/`.

### Tests
- `tests/test_pwa_assets.py` (+3, 14 total) reads `NAV_ITEMS` out of `App.jsx` and
  asserts the manifest cannot advertise a page the console does not implement, that the
  home page is the first sidebar entry, and that the bare install URL is labelled as
  Overview rather than guessed. The dead `#risk` shortcut is now a test failure, not a
  silent wrong page.

### Verified in a browser, not by reading the diff
Seven checks over the Chrome DevTools Protocol against the running console, all passing:
a fresh `/app/` load renders Overview at `#overview` with Overview highlighted;
a sidebar click navigates and records `#command-centre`; `/app/#risk` opens Risk
Management on a cold load (the previously-failing case); a reload stays on Risk;
`#not-a-real-page` falls back to Overview and normalises the URL; the MG logo goes home
and Back returns to the page before it; and no console errors, exceptions or failed
requests occurred on any of those pages.

### Overview, audited as the new home page
A browser audit of Overview found six defects, all fixed and re-verified:

- **Health badges conflated "off" with "broken".** `API authentication` and
  `Notifications` raised an amber `check` for features that are deliberately disabled
  on a local workstation, while `Market data` read `ok` with the provider reporting
  `verified=false, healthy=false`. A badge that cries wolf for intended settings is
  how a real failure gets scrolled past. Verdicts are now four-valued — `ok`, `off`
  (switched off, no action), `check` (worth a look), `down` — and provider health is a
  row of its own, separate from bar freshness, because a recent bar says nothing about
  a provider that has never been verified. The provider's own `detail` is shown beneath
  it instead of being discarded.
- **Secondary text failed WCAG AA.** `zinc-500` measured 3.8–4.1:1 against the
  console's near-black surfaces, at 10–12 px, on text that carries meaning (empty-state
  guidance, "adapter not connected", per-cell reasons). A `muted` token (#8F8F9B) was
  added and 177 ad-hoc `text-zinc-500`/`text-zinc-600` classes were replaced with it:
  measured 5.8:1 on the panel colour, still a visible step below body text.
- **The equity chart was an unnamed tab stop.** Recharts' accessibility layer made the
  SVG a focusable `role="application"` with no name. Charts are now labelled images
  (`role="img"` + a description the caller supplies, e.g. "Paper equity, reconstructed
  from closed paper trades") and are out of the tab order, since the same figures are
  on screen as text.
- **The toast was never announced.** It is the only confirmation that a click did
  something; it now carries `role="status"` and `aria-live="polite"`.
- **The mobile drawer was a modal that did not say so.** It now has
  `role="dialog"`, `aria-modal`, a name, focus moved to its close button on open, Tab
  contained inside it, Escape to close, and the hamburger reports `aria-expanded` /
  `aria-controls`.
- **The accounts table crushed its first column at 390 px** — "internal ledger, no
  broker order" wrapped over five lines. A 560 px minimum width lets the card scroll
  instead: the sub-line now takes two lines and the page still does not scroll sideways.

The heading outline was also fixed: the safety strip's title was a `<span>` and so
absent from the outline entirely; it and the drawer title are now `<h2>`s.

### A regression I introduced, and the guard that now catches it
The drawer accessibility change put a `useEffect` **above** the `useState`/`useRef`
it read. `vite build` passed — a temporal dead zone is a runtime error — and the
console then threw `ReferenceError: Cannot access 'f' before initialization` on every
route, rendering a blank page to any operator who loaded it.

The fix is one move of a block, but the lesson is the guard:
`frontend/scripts/smoke.mjs` (dependency-free CDP, `npm run smoke`) loads the built
bundle in headless Chrome, waits for React to mount and fails on any uncaught
exception, `console.error` or 4xx/5xx. `tests/test_console_smoke.py` runs it from the
Python suite, serving the bundle itself, and skips with a stated reason when node, a
browser or a build is missing. It was proved both ways: it fails on a deliberately
broken bundle and passes on the real one.

Suite: 1,225 → **1,226 passing**.

---

## [Unreleased] — backtest sweeps and walk-forward are registry-driven

### Fixed
- **`app/backtest/sweep.py` could only ever evaluate one strategy.** `SUPPORTED_STRATEGIES`
  was the one-element tuple `("ema_trend_rsi_adx",)`, `SWEEPABLE_PARAMS` and `DEFAULT_GRID`
  were hard-coded literals, and `expand_grid` returned `EmaTrendConfig` objects. A strategy
  registered in `app/strategies/registry.py` could therefore be assigned to an engine and
  traded, but could never be swept or walk-forward validated — tradeable but unauditable,
  which is the worst of both.
- `run_parameter_sweep` and `run_walk_forward` both still defaulted an omitted grid to the
  trend strategy's `DEFAULT_GRID`, so an `ema_cross` sweep with no explicit grid would have
  been handed parameters it does not declare and refused. Both now derive the default from
  the resolved spec. Found by reading the call sites, not by a test.

### Changed
- `supported_strategies()` returns `tuple(registry.keys())`; `sweepable_params(spec)` and
  `default_grid(spec)` derive from the strategy's own declaration.
- `expand_grid` returns `list[dict[str, Any]]` instead of `list[EmaTrendConfig]`, takes
  `strategy=`, and validates **and constructs** each combination. Bounds alone cannot
  express a cross-field rule such as `ema_slow > ema_fast`; only the strategy knows that
  one. This is why `expand_grid({"ema_fast": [200], "ema_slow": [100]})` still raises.
- `required_warmup`/`required_bars`/`_data_sufficiency_error` take the spec and report the
  shortfall in the strategy's own parameter names rather than `ema_fast=`/`ema_slow=`.
- `SWEEPABLE_PARAMS` survives as a module constant for `app.backtest`'s export list, now
  computed from the registry instead of typed by hand.

### Not what the docs said
`docs/STRATEGIES.md` claimed there was no walk-forward harness. There was: `run_walk_forward`
already planned non-overlapping folds, selected in-sample, evaluated on the untouched window
that follows, and excluded warm-up bars from selection. The actual gap was strategy coverage.
The page now says so instead of understating the code.

### A generated grid is deliberately small
`default_grid` varies at most three parameters, two values each — eight combinations. A
generated 2^N grid is a compute trap once walk-forward multiplies it by folds and bars per
fold. The trend strategy keeps its hand-written `DEFAULT_GRID` (48); any other strategy gets
a derivable default, and an operator who wants a wider grid passes one.

### Tests
- `tests/test_walk_forward_strategies.py` (14 tests): every registered strategy must be
  sweepable; an unregistered one is refused; a grid may not offer a parameter from another
  strategy; both reports run for both strategies; and the anti-leakage properties walk-forward
  exists to provide are re-asserted — test windows never overlap, never precede their own
  training window, and every fold states the parameters it selected. Two of them go through
  the HTTP routes rather than the library, because that is the path the console uses:
  `/api/backtests/walk-forward` with `strategy="ema_cross"` returns 200 with folds, and an
  unregistered name returns 400 (not 500) with the name in the detail.
- `tests/test_sweep.py`'s grid test now asserts the intent instead of the class: the default
  grid still expands to the documented combinations, still builds the documented strategy,
  and a self-inconsistent pair is still rejected.
- Suite: 1,208 → **1,222 passing**.

---

## [Unreleased] — the strategy section can configure every strategy

### Added
- `StrategySettings.cross_lookback` — the one parameter `ema_cross` declares that the
runtime config schema did not hold. Until now the console advertised a parameter it
could not save; saving silently left the strategy on its default.
- `StrategySettings.values()` — the unfiltered view `build_strategy` reads, next to
`to_strategy_config()` which is now filtered to what `EmaTrendConfig` accepts (so a
field belonging to another strategy cannot raise `TypeError`).
- `runtime.strategy_values()` — the accessor the builder uses; `strategy_config()`
remains for callers that expect a trend config object.
- `field_metadata("strategy")` now returns a `strategies` list per field, so the
console can group the form and hide a control that does not apply to the selected
strategy.
- `tests/test_strategy_config_sync.py` (12 tests) — the drift guard.

### The drift guard

Adding a strategy with a new parameter now fails the suite until the console can
configure it. Four assertions run against the live registry on every test run: every
declared parameter exists as a schema field; every schema field is read by some
strategy; no schema bound is wider than the strategy's own bound; types and defaults
agree. One test registers a fake strategy with an unknown parameter and asserts the
check fails, so the guard is proven to bite rather than assumed to.

### Verified
- `build_strategy(key="ema_cross", values={"cross_lookback": 2})` builds the
crossover with its own parameter, and a value belonging to the trend strategy is
ignored rather than rejected — the section is shared by design.

---

## [Unreleased] — notification history and retention

### Added
- `notification_events` (migration `0016`, additive) — every emitted event becomes a
row *before* delivery is attempted, with severity, category, account, engine,
scrubbed fields and the delivery outcome. An event that could not be delivered is
now visible afterwards, which was the whole point.
- `app/observability/store.py` — record, mark delivery, query, summarise, prune.
Every function is best effort: a monitoring store that can raise would turn a
Telegram outage into a trading failure, and a test proves a broken store does not
break the caller.
- `GET /api/notifications/events` (filterable by event, severity, category,
account, delivery status, window), `GET /api/notifications/summary` (counts plus the
newest twenty, for a dashboard tile), `POST /api/notifications/retention`.
- `scripts/prune_notifications.py` with `--report` and `--dry-run`.
- `docs/NOTIFICATIONS.md`, `tests/test_notification_store.py` (21 tests).

### Changed
- `Notifier.send()` records the event first, then stamps `delivered`, `failed`,
`suppressed` or `skipped`. Return values and all existing behaviour are unchanged,
which is why the 39 notification/command-centre tests still pass untouched.

### Fixed
- **A secret in a field was still being stored.** Scrubbing the *value* is not
enough: once a password is a bare string there is no `key=value` pattern left for a
redactor to match. A field whose **name** says it is a secret
(`password`, `token`, `secret`, `api_key`, `authorization`, …) is now replaced with
`***REDACTED***` regardless of its shape. Found by writing the test first.

### Retention
- Two ceilings, because either alone is wrong: `keep_days` (a quiet month must not
pin rows forever) and `keep_max` (a noisy hour must not fill the disk). The HTTP
route enforces a floor so nobody can ask "keep almost nothing" and wipe history,
and pruning touches monitoring rows only.

---

## [Unreleased] — strategy registry and a second strategy

### Added
- `app/strategies/registry.py` — `StrategySpec` + `ParameterSpec` with declared
  bounds, explicit registration, and three refusals: unknown key
  (`STRATEGY_NOT_FOUND`), undeclared parameter (`PARAMETER_UNKNOWN`), out-of-range
  value (`PARAMETER_OUT_OF_RANGE`). A strategy whose own rules are inconsistent is
  refused at build time (`STRATEGY_PARAMETERS_REJECTED`).
- `app/strategies/ema_cross.py` — a genuinely different second strategy (fast/slow
  EMA cross with close confirmation), so "engines can use different strategies" is
  demonstrable rather than declared.
- `app/strategies/builtins.py` — explicit registration of both strategies with 13
  and 6 parameters respectively, including the bounds the console will render.
- `GET /api/strategies` and `GET /api/strategies/{key}` — read-only catalogue, with
  timeframe support checks and an honest note that symbol support is a broker
  question, not a strategy whitelist.
- `signals.strategy_version` (migration `0015`, additive) — a signal records the
  version that produced it, so a later logic change cannot rewrite history.
- `tests/test_strategy_registry.py` (26 tests), including the no-look-ahead
  contract for both strategies and an assertion that their signal sets differ.

### Changed
- `build_strategy()` resolves through the registry; the historical signatures still
  work (no arguments, a dataclass from a parameter sweep, or `key=` + `values=`).
- `engines/factory.py::_strategy` now honours the account's `strategy_key`.
- The per-scope `strategy` configuration section is interpreted by whichever
  strategy the account names: declared fields apply, undeclared fields are ignored,
  missing fields take the strategy's registered default. Documented in
  `docs/STRATEGIES.md`.

### Fixed
- The new strategy initially produced **no signals at all**: it looked for an
  `atr` column while the indicator set emits `atr14`, and for `time` while the
  frame carries `timestamp`. Both are now resolved by name. A test asserts the
  crossover produces signals, so this cannot regress silently.

---

## [Unreleased] — installable PWA (mobile step 1)

### Added
- `frontend/public/manifest.webmanifest` — `standalone`, scoped to `/app/`, real
names, theme colour, two shortcuts.
- Real PNG icons (`192`, `512`, maskable `512`, Apple `180`) generated by
`scripts/make_pwa_icons.py` with `zlib` + `struct`: there is no image library in
this environment, and a manifest pointing at a missing icon is not installable.
- `frontend/public/sw.js` — network-first navigation, offline fallback, cache-first
for content-hashed assets, and an explicit refusal to touch `/api/`, `/metrics`,
`/health`, `/livez`, `/ready`, any non-GET, or anything carrying `Authorization`
or `X-API-Key`.
- `frontend/public/offline.html` — states that the engines run on the server, so
losing signal is not losing trades, and that account data is never cached.
- Service worker registration in `main.jsx`, production build only (a worker
caching the dev module graph looks like a code change that did not apply).
- `tests/test_pwa_assets.py` (11 tests), including the cache-policy assertions.

### Verified
- `npm run build` emits `manifest.webmanifest`, `sw.js`, `offline.html`, the four
icons and an `index.html` that references them.
- Served by FastAPI with the right types: `application/manifest+json`,
`text/javascript`, `image/png`.

---

## [Unreleased] — authentication (M1a)

### Added
- `app/auth/` — users, devices and refresh-token lineages, with **no new
dependency**: scrypt password hashing and HS256 JWTs are stdlib-only.
- `users`, `device_registrations`, `auth_sessions` (migration `0014`, additive).
- `/api/auth/{login,refresh,logout,me,devices,users}` (7 paths).
- Roles `viewer`/`operator`/`admin`: a viewer may read but a write answers
  `403 ROLE_REQUIRED`; a role change invalidates an existing token immediately.
- Refresh rotation with replay detection: reusing a rotated token revokes the
  whole lineage. Revoking a device kills its sessions in the same transaction and
  a revoked fingerprint cannot re-register.
- `scripts/create_user.py` (no default credentials anywhere), `docs/AUTH.md`.
- Tests: 44 new (12 primitives, 16 service, 16 HTTP), suite 1,094 → 1,138.

### Decisions
- Users are **off by default** and refuse to boot when enabled without
  `AUTH_JWT_SECRET` or without `API_AUTH_ENABLED`. The API key keeps machine
  authority, so nothing that worked before needs changing.
- JWT `alg` is never read from the token, `exp` is mandatory, and `iat` may not be
  in the future: the three classic JWT bypasses are refusals, not warnings.

### Fixed while building it
- SQLite returns naive datetimes for `DateTime(timezone=True)` columns while
  PostgreSQL returns aware ones, so comparing a stored timestamp with ``now``
  raised on SQLite only. All stored timestamps are now normalised to UTC before
  comparison.

---

## [Unreleased] — deployment readiness (M3a)

### Added
- `scripts/audit_host.sh` — read-only host audit (human, `--json`, `--priority`).
  Installs nothing, starts nothing, writes nothing outside `/tmp`; a test asserts
  it contains no destructive command.
- `deploy/nginx/auto.mtaagrid.com.conf` — separate site for the new hostname,
  TLS, rate limiting, `/docs` 404, proxy to `127.0.0.1:8010`.
- `.env.production.example` — fail-safe production template: auth on, paper mode,
  every broker path off, no real secret.
- `tests/test_deployment_isolation.py` (12 tests) — encodes the rule that this
  deployment cannot disturb the MtaaGrid production stack.
- Docs: `DEPLOYMENT.md`, `API_DOCUMENTATION.md`, `MOBILE_APP.md`, this file.

### Changed
- `docker-compose.prod.yml` is now unambiguously its own project: `name:
  forex-autobot`, volume `forex_pg` (was `mtaagrid_pg`), network
  `forex-internal`, database/user default `forex` (was `mtaagrid`), API bound to
  `127.0.0.1:8010` (was `:8000`), memory limits on both services, database still
  unpublished.

### Verified
- Full suite green; frontend builds; preflight 7 ok / 3 warn / 0 fail.

---

## [8386756] — MT5 connector (fail-closed demo sessions)

### Added
- `app/broker/mt5_connection.py` — nine connection states, `DEMO_VERIFIED`
  distinct from `CONNECTED`, exponential backoff (2→60 s), a heartbeat that
  demotes a link which stops proving it is demo, bounded transition trail, masked
  logins.
- `app/api/routes_mt5.py` — 11 read/session routes. **No order route**, by
  design: the safety middleware refuses order-shaped paths and a test asserts it.
- Settings: `MT5_ENABLED` (default false), `MT5_ENVIRONMENT` (default `unset`),
  `MT5_LIVE_TRADING_ENABLED` (must stay false; refuses to boot otherwise),
  connection timeout, reconnect, heartbeat interval — all validated.
- `scripts/verify_mt5_account.py`, `Mt5Panel` in the console, 6 MT5 notification
  events, `docs/mt5/*` (6 documents).
- Tests: 60 new (24 connection, 15 API, 14 config, 7 wiring), 1,082 total.

### Fixed
- **Fail-open environment check**: `MT5AccountAdapter._account_from` accepted a
  gateway payload that omitted `is_demo`, treating it as demo. It now uses the
  same fail-closed verification as the connector. All 66 existing MT5 tests still
  pass, which is the evidence that the bridge always reported the flag.

---

## [d8a7f3b] — schema repair + first real broker evidence

### Fixed
- **Production-blocking**: a schema quarantine renames an incompatible table to
  `<table>_legacy_v0`, and SQLite (≥ 3.25) and PostgreSQL rewrite *other* tables'
  foreign keys to follow the rename. On any upgraded database,
  `account_credentials` and `trading_engine_records` pointed at
  `trading_accounts_legacy_v0`, so storing a credential or registering an engine
  failed with `FOREIGN KEY constraint failed` — while a fresh test database never
  showed it. `repair_dangling_foreign_keys()` now rebuilds affected children on
  every boot, preserving rows, recreating indexes and reporting orphans rather
  than deleting them. The local database was backed up and repaired in place.

### Verified
- First real broker contact: 20 EURUSD H1 bars with `is_synthetic=False`; the
  account snapshot returned `VERIFIED`, balance/equity 997.86, 1,004 symbols,
  EURUSD id=1 / 5 digits / 100,000 contract. No order was sent.

---

## [b8dd30d] — M6 + M7: command centre and production deployment

### Added
- Trading Command Centre built from durable records only
  (`source.broker_io=false`): engines, orders, activity, realised performance with
  unknowns excluded.
- Notification events wired into the supervisor and the per-account engine.
- Process-per-engine (`ENGINE_RUNNER=process`), `/api/deployment/readiness`,
  `scripts/{preflight,drill_recovery,verify_authorisation,soak_demo}.py`, systemd
  units, production Compose.
- Tests: 991 → 1,021.

### Fixed
- A worker's broker session leaked when its loop ended by failure or policy; the
  `finally` is now idempotent and drops the worker so a resume reconnects.

---

## [3afc0e2] — M5: risk and execution from broker facts

### Added
- Broker-grid sizing (contract size, volume step, pip value), notional exposure
  caps (gross/symbol/currency), durable per-account trading day, seven protective
  policies, account-scoped halt and release.

---

## [8de514c] / [0cd7fd9] — M4: independent supervised engines

### Added
- Durable seven-state engine machine, one worker per account, start/pause/resume/
  stop/restart/reconcile/emergency-stop, per-account risk context, idempotent
  submission with a deterministic `client_order_id`.

---

## [4d170c0] — M3: multi-account MT5 Windows gateway

### Added
- `bridge/mt5_bridge/`: FastAPI service, one terminal process per account,
  `LiveAccountRefused`, bearer token compared with `hmac.compare_digest`, optional
  TLS, 30+ routes; Linux-side `MT5GatewayClient` and per-account adapter.

---

## [a7179a5] / [a5e6da4] — M2: cTrader per account

### Added
- OAuth 2.0 with refresh, read-only sessions with an 11-type allow-list,
  discovery, symbols, trendbars, positions, deals, reconciliation, honest equity
  (unpublished values are `null`, never zero), live-host refusal.

---

## [52006fc] — M1: multi-account foundation

### Added
- Six tables, Fernet credential encryption with rotation, account CRUD with
  `owner_scope` isolation, live-authorisation request/revoke, scoped configuration
  registry (5 scopes, preview, revisions, rollback), console panels.

---

## Known limitations (carried forward, not regressions)

* No real MT5 terminal has been connected; no demo order has been sent to any
  broker.
* The PostgreSQL migration chain has never executed online.
* No user model, devices, sessions or RBAC: one shared API key.
* No Android app, no PWA manifest, no push channel.
* One strategy exists (`ema_trend_rsi_adx`); the registry and the other nine
  candidates are not built.
