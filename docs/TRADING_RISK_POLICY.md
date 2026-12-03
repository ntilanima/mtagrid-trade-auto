# MtaaGrid Auto — Trading Risk Policy

This is the authoritative list of money limits the code enforces. Every item is
implemented in `app/risk/gate.py` (decision), `app/risk/sizing.py` (size),
`app/execution/engine.py` (broker path) or `app/paper/service.py` (simulated
ledger), and each has a test.

---

## 1. Enforcement principle

The gate is a pure function: `evaluate_signal(signal, context, config)` returns
`RiskDecision(approved, codes, reasons, checks, sizing)`. It cannot be
pre-approved by a caller, an AI response or a request body, and every rule it
applied is reported in `checks` (true/false) so a rejection is auditable.

A rejection is a **decision**, not an exception, until the engine converts it
into an audited `rejected` ledger row and a `RiskLimitBreached`.

---

## 2. Limits

| Rule | Setting (default) | Code / behaviour |
|---|---|---|
| Risk per trade | `RISK_PER_TRADE_PCT=0.25` | budget = equity × pct; `planned_loss ≤ budget` or reject |
| Daily loss limit | `DAILY_LOSS_LIMIT_PCT=1.0` | realised P&L vs day opening balance (broker-reconciled) |
| Weekly loss limit | `WEEKLY_LOSS_LIMIT_PCT=3.0` | realised P&L since Monday, from the daily ledger rows |
| Monthly loss limit | `MONTHLY_LOSS_LIMIT_PCT=8.0` | realised P&L since the 1st of the month |
| Max drawdown | `MAX_DRAWDOWN_PCT=10.0` | equity vs high-water mark (daily peak ∪ weekly peak) |
| Consecutive losses | `MAX_CONSECUTIVE_LOSSES=4` | closed positions in a row with negative realised P&L |
| Max daily trades | `MAX_DAILY_TRADES=6` | durable counter (`execution_control`), survives restart |
| Max open positions | `MAX_OPEN_POSITIONS=3` | broker/paper positions |
| Max open risk | `MAX_OPEN_RISK_PCT=1.0` | Σ planned loss of open positions + new ≤ equity × pct |
| Currency concentration | `MAX_POSITIONS_PER_CURRENCY=2` | count of open symbols sharing base/quote |
| Positions per symbol | `MAX_POSITIONS_PER_SYMBOL=1` | count of open positions on the same instrument |
| Trading session | `sessions.enforce` (default **off**) | optional UTC window + session + weekday filter |
| Missing candles | `market_data.missing_candle_policy` (default `report`) | `block` refuses entries while a gap exists |
| Min reward:risk | `MIN_REWARD_RISK=1.5` | target distance / stop distance |
| Spread allowance | `MAX_SPREAD_PIPS=2.0` | executable quote spread |
| Bar freshness | `MAX_DATA_AGE_MULTIPLE=3.0` | newest bar age ≤ 3 × timeframe |
| Quote freshness | `MAX_QUOTE_AGE_MINUTES=5.0` | executable quote age |
| Lot bounds | `MIN_LOT_SIZE`, `LOT_STEP`, `MAX_LOT_SIZE` | never rounded **up** past the budget |
| Contract size / pip | `CONTRACT_SIZE=100000` + per-instrument pip size | per-symbol, not one global pip value |
| Account currency conversion | static `USD_JPY`, `USD_CHF`, `USD_CAD`, `USD_KES` | documented as configuration, not live quotes |
| Broker volume rules | `InstrumentSpec` | floor to step; below the broker minimum ⇒ reject |
| Broker stop distance | `InstrumentSpec.min_stop_distance` | checked before submission |
| Kill switch | global, persisted | blocks new orders; protective management continues |

### 2.1 Sizing maths

```
budget          = equity × RISK_PER_TRADE_PCT / 100
pip_value       = CONTRACT_SIZE × pip_size × quote→account rate
stop_risk/lot   = stop_pips × pip_value
costs/lot       = spread_pips × pip_value + 2 × commission_per_lot
per_lot_loss    = stop_risk/lot + costs/lot
raw_lots        = budget / per_lot_loss
lots            = floor(raw_lots / LOT_STEP) × LOT_STEP      (never rounds up)
planned_loss    = lots × per_lot_loss        → must stay ≤ budget
```

If the floored size is still above budget (numerical edge), one step is
subtracted. If the result is below the broker minimum, the trade is **rejected**
rather than opened oversized.

### 2.2 `planned_loss` vs `risk_amount`

`risk_amount` is the budget; `planned_loss` is the worst case the sized position
can lose, **including** spread and round-trip commission. Open risk uses
`planned_loss`, so costs cannot be spent twice. Backtests report
`max_planned_loss_ratio` and `risk_budget_breaches` (must be 0).

---

## 3. Kill switch

* **Global and persisted** (`execution_control.scope = 'global'`). It can be
  engaged before any broker is connected and survives a restart.
* Blocks: new orders, new paper positions, engine release of the halt.
* Does **not** block: protective management (break-even, trailing, partial
  close, time exit), reconciliation, disconnecting.
* Releasing requires the typed mode name (`demo`) and an armed layer; a release
  that cannot be persisted is refused, so a restart cannot silently re-arm.
* Existing positions are never closed automatically by the switch: closing is a
  separate, explicitly authorised action.

---

## 3b. Runtime-configurable vs deployment-fixed

Every limit above is editable in **Settings → Risk management** (and sessions /
market data in their own tabs). Validation is server-side and cross-field:

* `daily ≤ weekly ≤ monthly`;
* `risk per trade ≤ total open risk`;
* `min R:R ≤ strategy reward target` (otherwise every signal would be rejected).

What is **not** editable, in any tab or any request body: trading mode, the
execution layer, live authorisation, dual execution, credentials, account
balances. The deployment remains the ceiling and a runtime value can only
restrict behaviour. A restriction switch (`restrictions.paused`) and the kill
switch can stop orders; nothing in the console can start them.

## 4. Data-integrity precondition

A signal is refused when the bar or the quote is stale, when the OHLC series is
trivially invalid, or when the daily P&L baseline cannot be reconciled. There is
no "assume fresh" fallback and no silent substitution of synthetic prices for a
real feed: a failed provider leaves the last stored bars in place, reports a
warning, and emits a `market_data_failure` notification.

---

## 5. What this policy does **not** model (documented limitations)

1. **Swap / overnight financing** — not charged in the paper or backtest ledger.
2. **Slippage** — executions are modelled at the quote; no slippage distribution.
3. **Margin calls** — margin usage is reported but not gated; free margin is not
   a trade precondition yet.
4. **Session calendar** — weekends are excluded from expected bars; public
   holidays are reported as gaps.
5. **Correlation matrix** — currency clustering is a proxy, not a covariance
   model.

Any of these being wrong makes results *optimistic*, not safer: they must be
addressed before real-money use.

---

## 6. Governance rules for changes

* A limit may be tightened freely; loosening one requires a documented decision
  and an updated test.
* No test may pass because a risk check was disabled.
* No strategy, AI component or HTTP request may set a risk parameter.
* The dashboard displays values; it never computes or bypasses them.
