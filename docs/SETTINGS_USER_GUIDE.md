# MtaaGrid Auto — Settings User Guide

How to configure the bot from the operator console. No Python file and no `.env`
edit is needed for anything described here; the few things that **do** need the
environment are marked clearly.

Open the console at `http://127.0.0.1:8000/` (or `/app/`) and choose **Settings**.

---

## The one rule to remember

> The browser configures **how the bot behaves**.
> It cannot configure **whether trading is allowed**.

Everything that could enable a real order — trading mode, the execution layer,
live trading, dual execution, broker credentials — is owned by the deployment.
Those values are displayed, never editable. This is deliberate: a browser session
should not be able to arm a trading account.

---

## Saving, cancelling and errors

* Each tab loads the current values. **Save changes** is enabled only when you
  have actually changed something; an **unsaved changes** badge appears.
* **Cancel** discards your edits. Switching tabs with unsaved edits asks first.
* A bad value is rejected by the server and the message appears under the field.
  Nothing is stored until every value is valid.
* **Restore defaults** returns that whole group to the documented defaults
  (0.25% risk per trade, 1.0% daily limit, 3% weekly, 8% monthly, 10% drawdown).
* A field marked **restart** or **reconnect** needs that action before the running
  component uses it.

---

## 1. General

Display preferences and defaults: application name, display currency, default
symbol and timeframe, the watchlist, refresh interval and display time zone.

* The default symbol must be in the watchlist — otherwise saving is refused.
* Nothing here touches an account. Display currency formats numbers; it does not
  convert balances.

## 2. Broker connections

Read-only status plus a connection test. You will see whether credentials are
present (never the values), the masked login or account id, the environment, and
the cTrader token expiry.

* **Test connection** connects, reads the account, disconnects, and reports
  `orders sent 0`. A green result means *the credentials work*, not *trading is
  authorised*.
* **Credentials are rotated in the deployment.** Edit `.env`, restart the app. If
  you were expecting a password box here: it is intentionally absent.
* On Ubuntu, MT5 runs as a simulated terminal or through an external Windows/Wine
  bridge; the page says which one is configured.

## 3. Account management

The paper ledger and any connected broker accounts, side by side.

* Balances are never mixed: paper, MT5 demo and cTrader demo are separate records.
* Balances are not editable here. A balance is a fact from a ledger, not a
  preference.
* The live account is shown as locked.

## 4. Trading mode

What the deployment is enforcing, and why:

* **Paper trading** — active by default and independent of any broker.
* **Broker demo trading** — only possible when the deployment has enabled the
  execution layer; the risk gate and permission matrix still apply.
* **Live trading** — locked. No control on this page changes that.

Use this page to confirm posture, not to change it.

## 5. Broker routing

* `research_only` — nothing is ever submitted to a broker.
* `mt5_only` / `ctrader_only` — one broker.
* `hybrid_*` — a primary broker; the second receives the signal only if dual
  execution is enabled in the deployment (it is not).
* Choosing a cTrader route requires cTrader execution to be authorised; otherwise
  the server refuses the change with an explanation.
* Routing changes are applied on the next reconnect.

## 6. Risk management

The money limits. Defaults are conservative; the server rejects incoherent
combinations, for example:

* daily ≤ weekly ≤ monthly loss limits,
* risk per trade ≤ total open risk,
* minimum R:R ≤ the strategy's reward target (otherwise every signal is blocked).

Raising a limit is a deliberate act: the change is audited with the previous and
new values. Lowering limits takes effect immediately; open positions are not
force-closed.

## 7. Strategy configuration

The 13 parameters the implemented strategy actually reads: EMA periods, RSI
window and bands, ADX floor, ATR stop multiple, reward target, pullback lookback.

* Indicators the strategy does not consume (MACD, Bollinger, Stochastic RSI) are
  not presented as entry rules.
* Changing parameters affects **new** signals. Positions already open keep the
  stop and target they were opened with.
* `Restore defaults` returns the documented EMA/RSI/ADX setup.

## 8. Market data

Provider, history depth, maximum bar age and the missing-candle policy
(`report` keeps analysing and flags gaps; `block` refuses entries while one
exists). The lower panel shows the live quality for the selected symbol — rows,
missing bars, duplicates, source — and a **Sync now** button.

* `ctrader` cannot be selected unless the deployment has approval, credentials
  and the transport enabled; until then only the labelled synthetic feed is
  available.
* A stale feed blocks entries. The console never substitutes fabricated candles.

## 9. Trading sessions

Off by default, so nothing changes until you switch it on.

* **Enforce session filter** — when on, entries are only allowed inside the
  selected sessions, on the selected days, within the UTC window.
* Sessions (UTC): Sydney 21–06, Tokyo 00–09, London 07–16, New York 12–21.
* **Block weekend entries** stays on unless you have a reason.

When a signal arrives outside the filter, the risk gate reports
`TRADING_SESSION` and the trade is skipped — it is a decision, not an error.

## 10. Execution permissions

The matrix (live locked, global execution disabled, demo layer state, paper
available, dual execution) plus **one** control: **Pause order submission**.

* Pausing stops new orders immediately; protective management and reconciliation
  keep working.
* It cannot *enable* anything. Turning it off restores whatever the deployment
  already permits — nothing more.
* The kill switch itself lives on **Automated trading** and is persisted across
  restarts.

## 11. Notifications

Master switch and per-event selection (signals, risk rejections, connection
failures, stale data, daily summary, kill switch, exceptions…). **Send test**
sends one monitoring message and cannot trade.

The Telegram token and chat id stay in the deployment; if they are not set, the
channel is simply disabled and the page says so.

## 12. Security & audit

Auth posture, settings version and the change history: when, which group, actor,
result and the changed values (redacted). Secrets never appear here.

If authentication is disabled, this page warns that it is a local-development
posture; a staging or production deployment refuses to start without it.

---

## Things that still need the environment

| Task | Where |
|---|---|
| Broker logins, client secrets, OAuth tokens | `.env` + restart |
| Telegram bot token / chat id | `.env` + restart |
| Trading mode, execution layer, live authorisation, dual execution | `.env` (deployment decision) |
| Database URL, API key, host/rate limits | `.env` (infrastructure) |
| Paper starting balance, account currency | deployment (ledger identity) |

---

## Troubleshooting

| Symptom | Meaning / fix |
|---|---|
| "resolved defaults are in force" banner | a stored group failed validation (for example after an upgrade); it was audited and defaults are used — re-save the group |
| Save rejects a value you did not touch | a cross-field rule failed (limits ladder, watchlist, R:R vs target); the message names the field |
| Routing change rejected | the target broker is not authorised by the deployment |
| Test connection refused | adapter not configured/approved; the message carries the code (`BROKER_NOT_CONFIGURED`, …) |
| Settings page shows a key prompt | the deployment requires `X-API-Key`; paste it once per tab |
| Values look stale after a change | a `reconnect`/`restart` badge is shown; reconnect the adapter or restart the app |
