# M6 — Trading Command Center

**Status:** implemented and unit-tested. No commit was made, as instructed. As with
M2–M5, **no real broker session has been driven yet** (see "Honest limits").

M6 is the operator's single view of the platform: engines, accounts, orders, risk,
realised performance and notifications, in one snapshot that the browser can poll
without touching a broker.

---

## 1. The design decision that matters most

**The command centre performs no broker I/O.**

A dashboard refreshing every five seconds is fine for a database and hostile to a
broker API. If the snapshot opened a session per account, one browser tab would
become a load test on cTrader and on the Windows MT5 gateway, and the first thing to
break would be the trading that matters more than the picture of it.

So the snapshot is assembled **only** from the platform's own records:

| Question | Source |
| --- | --- |
| Is the engine running? | `trading_engine_records` + the live supervisor view |
| What orders exist? | the ledger (`execution_records`) |
| What happened? | the append-only event stream (`execution_events`) |
| How is the account doing? | `account_daily_state` + halt scopes |
| What did it earn? | settled ledger rows (`profit` reported by the broker) |
| Are alerts working? | the notifier's counters |

The payload says so (`source.broker_io: false`) and lists the endpoints that *do*
open a broker session, so nothing on the page can be mistaken for a live balance it
never read.

---

## 2. What M6 adds

### 2.1 One snapshot — `GET /api/command-centre`

```
deployment   app, version, environment, trading mode, live locked?, global halt
engines      running / errors / stale / registered + every engine's live state
accounts     each account with its engine, halt scope and fired policies
orders       today's counts by status and account + the open ledger rows
risk         each account's trading day: opening balance, high-water, realised, streak
performance  realised metrics over 30 days (see 2.3)
activity     the newest execution events
notifications configured?, sent / suppressed / failures, event catalogue
```

### 2.2 Activity — `GET /api/command-centre/activity`

The append-only event stream, newest first, optionally filtered by account. Rows
written before accounts existed have no `account_id`; the response says the filter is
exact rather than quietly including them.

### 2.3 Performance — `GET /api/analytics/performance`

Realised performance from **settled** orders only:

`trades`, `wins`, `losses`, `breakeven`, `incomplete`, `win_rate`, `gross_profit`,
`gross_loss`, `net`, `average_win`, `average_loss`, `profit_factor`, `expectancy`,
`largest_win`, `largest_loss`, `max_consecutive_losses`, and a per-day `series`.

A row whose `profit` is `None` is **not** a zero: it is counted as `incomplete` and
excluded from every ratio, and the response states that in its `note`. Ratios that
have no sample (`win_rate` with no decided trades, `profit_factor` with no losses)
are `null`, never `0` or `∞`.

### 2.4 Notifications that name the event

`Notifier` gained `render()` (the exact text, used by the preview) and
`notify_async()` (a daemon thread, so a slow chat never stalls a tick). Eight
account-level events joined the catalogue and the default selection:

`engine_started`, `engine_stopped`, `engine_paused`, `engine_error`,
`engine_policy_pause`, `order_submitted`, `order_rejected`, `exposure_blocked`.

| Where | Event |
| --- | --- |
| supervisor start / stop / pause | `engine_started` / `engine_stopped` / `engine_paused` |
| startup, tick or loop failure | `engine_error` |
| a protective policy pauses the engine | `engine_policy_pause` |
| order submitted to the broker | `order_submitted` |
| broker refused the order | `order_rejected` |
| a halt refused the order | `kill_switch` |
| an exposure cap refused the order | `exposure_blocked` |

`POST /api/notifications/preview` renders a message **without sending it**, so
checking the wiring cannot message a real chat. Delivery remains optional: a disabled
notifier counts nothing as sent, and no trading decision reads a delivery result.

### 2.5 Console

A new **Command Centre** page (now the landing page) with:

* six headline tiles — engines running, engine errors, accounts, orders today,
  realised 30-day P&L, win rate;
* an engine table: state, ticks, orders submitted/rejected, heartbeat age, and the
  account's halt or policy state;
* a realised-P&L-by-day chart (recharts) that shows "no settled trades yet" instead
  of a flat zero line when the sample is empty;
* the open ledger orders, with a note that broker positions are read on the account

---

## 3. Files

```
app/command_centre/service.py      the durable snapshot
app/execution/history.py           ledger and event queries (open orders, counts, stream)
app/analytics/ledger.py            realised performance from settled orders
app/api/routes_command_centre.py   command-centre, activity, performance, notifications
app/observability/notifications.py render(), notify_async(), eight new events
app/engines/supervisor.py          lifecycle + error announcements
app/execution/account_engine.py    order, refusal, halt and exposure announcements
frontend/src/pages/CommandCentre.jsx  the page
```

No migration: M6 reads what M1–M5 already persist.

---

## 4. Tests (35 new)

* `tests/test_command_centre.py` (15): snapshot shape, engine join, halt/policy
  counting, order counts by status and account, activity limit and filter, the
  **no-broker-I/O** guarantee (the session service is patched to raise), performance
  summary, API responses, preview with and without an unknown event, path naming,
  notification status catalogue.
* `tests/test_analytics_performance.py` (8): ratios, unknown profit excluded,
  streaks, breakeven, per-day series, exact account filter, window.
* `tests/test_notification_wiring.py` (12): start/stop/pause/policy/error
  announcements, order submitted/rejected, kill switch, exposure block, disabled
  notifier, injected sender, failing sender, async queueing.

---

## 5. Honest limits

1. **No broker has been driven yet.** The command centre shows what the platform
   recorded; the first real fill and the first real Telegram message are still
   outstanding operator evidence.
2. **"Real-time" means polling.** The page refreshes every five seconds; there is no
   websocket and no server push. Positions and balances remain one deliberate request
   away, by design.
3. **Performance is per ledger row**, not per broker position. A partial close is one
   row with its own broker-reported profit; positions still open contribute nothing to
   realised P&L (correctly, but worth knowing).
4. **The chart is UTC-day grouped and not interpolated.** Quiet days are absent.
5. **Notifications are Telegram-only and outbound-only.** There is no inbound command
   channel, and delivery failure never changes behaviour.
6. **`incomplete` rows will be common on a fresh install** — every order the platform
   has not seen settle has no broker-reported profit. That is the honest state, not an
   error.

  page, not from this poll;
* the live activity feed;
* a footer callout stating what the snapshot does and does not contain.
