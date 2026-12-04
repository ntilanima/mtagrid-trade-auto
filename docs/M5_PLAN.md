# M5 — Advanced risk and execution management

**Status:** implemented and unit-tested. As with M2–M4, **no real broker session
has been driven by an engine yet** (see "Honest limits").

M4 gave each account a supervised worker, but it sized from deployment defaults
and compared realised P&L against the *current* balance. M5 fixes the three things
that made those limits approximate, and adds the controls that go with them:

1. **Sizing from the broker's instrument**, not from a global lot step;
2. **A durable per-account trading day**, so daily/weekly/monthly and drawdown
   limits are exact and survive a restart;
3. **Exposure in money** — gross, per symbol and per currency leg — enforced before
   an order is reserved;
4. **Protective policies** that pause an engine and halt its account on their own,
   plus the operator controls to halt and release a single account.

---

## 1. What M5 had to satisfy

| Requirement | Implementation | Enforcement |
| --- | --- | --- |
| Size what the broker can trade | `app/risk/account_sizing.py` floors to `volume_step`, refuses below `volume_min`, caps at `volume_max`, uses the instrument's `pip_size`/`contract_size` | `tests/test_account_sizing.py` |
| Never widen the risk budget to fit the grid | `BELOW_BROKER_MINIMUM` is a refusal, not a round-up; costs are inside `planned_loss` | `test_a_broker_minimum_above_the_budget_is_refused`, `test_costs_are_inside_the_budget` |
| Loss limits measured from the day's opening balance | `account_daily_state.opening_balance`, written once per day | `test_later_observations_never_rewrite_the_opening_balance` |
| Drawdown from a real high-water mark | `account_daily_state.high_water_equity`, raised on every observation | `test_the_high_water_mark_only_rises` |
| Exposure caps in notional | `app/risk/exposure.py` + `project_order` before the ledger reservation | `tests/test_exposure.py` |
| An unmeasurable position is not a zero | `ExposureReport.unknown`; a projection that cannot be priced is refused (`EXPOSURE_UNKNOWN`) | `test_an_unmeasurable_projection_is_refused_not_ignored` |
| Policies pause, never flatten | `app/engines/policies.py` returns an action; `EngineSupervisor._apply_policy_stop` pauses + halts the account scope | `test_a_policy_stop_pauses_the_engine_and_halts_its_account` |
| A pause survives a restart | the account halt is durable (`execution_control` scope `account:<uuid>`) | `test_a_policy_pause_can_be_resumed_by_an_operator` |
| One account's halt cannot stop another | per-account scope; global scope untouched | `test_a_halt_blocks_that_account_only` |
| Releasing is deliberate | `POST /api/accounts/{id}/risk-release` requires the account name | `test_release_requires_the_account_name` |
| Unknown facts never fire a policy | `evaluate_policies` skips a comparison whose fact is `None` | `test_unknown_facts_never_fire_a_loss_policy` |

---

## 2. The pieces

```
app/risk/
  account_sizing.py   size_for_instrument(): the broker's volume grid and pip value
  exposure.py         ExposureReport, compute_exposure(), project_order()
  account_state.py    AccountDailyStateService: opening balance, high-water, policies
  gate.py             evaluate_signal(..., sizer=..., pip_value=...) hooks
app/engines/
  policies.py         the seven protective policies
  worker.py           observes the day, sizes per signal, evaluates policies each tick
app/execution/
  account_engine.py   broker-fact sizing, exposure projection, account halt scope
app/api/
  routes_risk.py      risk-state, exposure, risk-halt, risk-release
```


### 2.1 Sizing

```
budget      = equity × risk_per_trade_pct
per_lot     = stop_pips × (contract_size × pip_size × fx_rate) + spread + commission
raw_lots    = budget / per_lot
lots        = floor(raw_lots / volume_step) × volume_step   → clamp [volume_min, volume_max]
```

`BELOW_BROKER_MINIMUM` means the smallest trade the broker accepts would risk more
than the budget. The order is refused; the alternative — rounding up and quietly
over-risking — is exactly the failure the gate exists to prevent.

### 2.2 The trading day

`account_daily_state` holds one row per account per UTC day:

| Field | Written by | Meaning |
| --- | --- | --- |
| `opening_balance`, `opening_equity` | first observation of the day | the reference the loss limits use |
| `high_water_equity` | every observation (max) | the drawdown peak the broker does not publish |
| `realised_pnl`, `trades_closed`, `consecutive_losses` | the worker, from the broker's deal history | what happened today |
| `policy_state` | the supervisor, when a policy fires | which limit stopped the engine, and why |

### 2.3 Exposure

Notional = `volume × contract_size × price × fx(quote → account currency)`. Every
position consumes **both** legs of its pair, so EURUSD + GBPUSD + EURGBP all use
EUR, GBP and USD. Three caps: gross (sum of magnitudes), per symbol, per currency
leg. Long and short are both reported: gross for leverage, net for reading.

### 2.4 Policies

| Code | Trigger | Action |
| --- | --- | --- |
| `DAILY_LOSS_LIMIT` | realised today ≤ −opening balance × daily % | pause + halt account |
| `WEEKLY_LOSS_LIMIT` | same over the ISO week | pause + halt account |
| `MONTHLY_LOSS_LIMIT` | same over the calendar month | pause + halt account |
| `MAX_DRAWDOWN` | equity ≤ high-water × (1 − drawdown %) | pause + halt account |
| `CONSECUTIVE_LOSSES` | streak ≥ limit | pause + halt account |
| `BROKER_SESSION_LOST` | three consecutive market-data failures | pause + halt account |
| `MARKET_DATA_STALE` | no data for three intervals (floor 180 s) | pause + halt account |

A policy never closes a position: closing is a broker action with costs, and a
protective pause must not become an unplanned exit.

---

## 3. API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/accounts/{id}/risk-state` | today's baseline, policies, halt scopes, engine state, 14-day history |
| GET | `/api/accounts/{id}/exposure` | open notional by symbol and currency leg, caps and headroom |
| POST | `/api/accounts/{id}/risk-halt` | halt this account and pause its engine |
| POST | `/api/accounts/{id}/risk-release` | release the halt and clear today's policy flags (account name required) |

No path contains `orders`, `execute`, `execution`, `live` or `funding`
(`test_risk_paths_never_use_a_forbidden_segment`).

---

## 4. Console

`Settings → Account registry → <account>` gained a **Risk and exposure** card:

* the trading day: opening balance, high-water equity, realised P&L, streak, trades;
* the policies that fired today with the message that explains each one;
* **Halt this account** and **Release halt** (name-confirmed), with the note that a
  halt never closes a position;
* **Measure exposure**, which reads the account's broker session on demand and
  shows gross/net, each currency leg against its cap, and any position it could not
  price (with the reason).

---

## 5. Migration

`0013_risk_management`:

* creates `account_daily_state` (unique on `account_id` + `trading_day`);
* widens `execution_control.scope` to 64 characters so `account:<uuid>` fits
  (a no-op on SQLite, an `ALTER` on PostgreSQL; both handled with
  `batch_alter_table`).

---

## 6. Honest limits

1. **No broker has been driven yet.** Every M5 test uses a fake adapter or a
   monkeypatched snapshot. The first real exposure measurement and the first policy
   pause against a demo account are outstanding operator evidence.
2. **Week and month policies depend on broker history.** cTrader and MT5 both
   publish deals, but if the history read fails the policy is skipped and the gate
   blocks entries with `PNL_UNKNOWN` instead — refusing to trade on unknown P&L is
   the safe half, but it is not the same as knowing the weekly loss.
3. **The exposure API uses the application instrument table** (100,000 units per
   lot) because the read-only snapshot does not carry a contract size. The *engine*
   uses the adapter's `InstrumentSpec`; a symbol outside the table is reported as
   unmeasured rather than guessed.
4. **Policies are evaluated once per tick**, so a breach is acted on within one
   interval (default 60 s), not instantly. Nothing is co-located with the broker.
5. **A released halt re-checks, it does not forgive.** If the loss still stands,
   the engine pauses again on the next tick. There is no "ignore once" switch on
   purpose.
6. **FX rates used for conversion are configuration values, not live quotes**, and
   the API view's contract size is the documented convention rather than a
   broker-verified figure. Both are stated in the response (`spec_source`) instead
   of being hidden.
