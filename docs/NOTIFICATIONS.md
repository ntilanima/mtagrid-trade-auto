# Notifications

**Status: durable history implemented; one delivery channel (Telegram); no push
yet.** Every event the platform emits is now a database row *before* delivery is
attempted, which is what makes the Android push channel and a notifications panel
possible — neither exists yet.

---

## 1. What changed and why

A notification used to be a log line. That answers "it was sent" and nothing else:
no history, no answer to *what happened at 03:14*, no way for a phone to fetch
anything, and — worst — no record at all when delivery failed, because the failure
*was* the log line.

Now `Notifier.send()` writes a `notification_events` row first, then attempts
delivery and stamps the outcome:

| `delivery_status` | Meaning |
|---|---|
| `pending` | Written, delivery not yet resolved (a process that died mid-send) |
| `delivered` | The channel accepted it, with a timestamp |
| `failed` | The channel raised or refused; `delivery_error` says why |
| `suppressed` | Rate limited, or excluded by the operator's event selection |
| `skipped` | No channel is configured — the common local case |

`skipped` is the important one for honesty: on a laptop with no Telegram token,
events are still recorded and are visibly *not* delivered.

---

## 2. Shape of a row

`occurred_at`, `event`, `severity`, `category`, `message`, `fields`, `account_id`,
`engine_id`, `environment`, `delivery_*`, `source`.

Severity and category are derived from the event name by one table in
`app/observability/store.py`, so a new event cannot invent a severity:

| Severity | Events (examples) |
|---|---|
| `critical` | `kill_switch`, `system_exception`, `mt5_account_refused` |
| `error` | `engine_error`, `broker_connection_failure` |
| `warning` | `engine_paused`, `order_rejected`, `exposure_blocked`, `mt5_disconnected`, `market_data_failure` |
| `info` | `engine_started`, `order_submitted`, `mt5_demo_verified`, `daily_summary` |

An event name that is **not** in the table is still recorded, as `info`/`system`.
An unknown name is a fact; dropping it would be the lie.

---

## 3. Redaction happens before the write

Two independent rules, and the first one was found by a test:

1. **A field whose *name* says it is a secret is never stored.** `password`,
   `token`, `secret`, `api_key`, `authorization`, `credential`, `private_key`,
   `refresh_token`, `access_token` → `***REDACTED***`, whatever the value looks
   like. Scrubbing text alone is not enough: by the time a value is a bare string
   there is no `key=value` pattern left for a regex to match.
2. **Everything else is passed through `scrub_text()`**, the same redactor the
   logging layer uses, for both `message` and each field value.

Redacting on *read* would mean the secret was already in the database.

---

## 4. Reading it

```bash
curl -s -H "X-API-Key: $KEY" "localhost:8000/api/notifications/events?limit=50"
curl -s -H "X-API-Key: $KEY" "localhost:8000/api/notifications/events?severity=error&days=7"
curl -s -H "X-API-Key: $KEY" "localhost:8000/api/notifications/events?account_id=<uuid>"
curl -s -H "X-API-Key: $KEY" "localhost:8000/api/notifications/summary?days=7"
```

`summary` returns counts per severity plus the newest twenty, which is the shape a
dashboard tile and a phone list both want. Reads never raise: an unavailable store
returns an empty list rather than a 500, because a monitoring read must not be the
thing that breaks the console.

---

## 5. Retention

Two ceilings, because either alone is wrong — a quiet month pins rows forever, a
noisy hour fills the disk before the day limit bites.

```bash
python scripts/prune_notifications.py --report            # counts only
python scripts/prune_notifications.py --days 30 --max 5000
curl -X POST "localhost:8000/api/notifications/retention?keep_days=30&keep_max=5000"
```

The HTTP route enforces a floor (`keep_max >= 100`, `keep_days >= 1`) so a caller
cannot ask "keep almost nothing" and wipe history. Pruning deletes **monitoring
rows only** — never a trade, signal, account or audit record, and a test asserts
that.

Not yet scheduled: there is no cron entry or in-process timer. Put
`scripts/prune_notifications.py` in the host's crontab, or call the endpoint from
whatever scheduler the deployment uses.

---

## 6. What is still missing

* **No push channel.** Android push (FCM) needs a device-token table and a sender;
  the event rows are the prerequisite, not the delivery mechanism. `docs/MOBILE_APP.md`
  step 5.
* **No delivery retry.** A `failed` event stays failed; nothing re-sends it. That is
  deliberate for now — a retry loop against a rate-limited channel needs backoff and
  a dead-letter policy, which is its own piece of work.
* **No read/unread state per operator.** Events are a stream; there is no per-user
  acknowledgement, which matters once more than one person uses the console.
* **Telegram remains the only channel**, and it is monitoring only: it cannot open,
  close or resize anything, and trading never depends on delivery.
