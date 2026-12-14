# MtaaGrid Auto — Operations Runbook

Everything an operator needs during an incident. Commands assume the deployment
from `docs/DEPLOYMENT_GUIDE.md` (`/opt/mtaagrid`, compose file
`docker-compose.prod.yml`). Locally, drop the `docker compose … exec app` prefix.

---

## 1. Daily checks (2 minutes)

```bash
cd /opt/mtaagrid
./scripts/healthcheck.sh http://127.0.0.1:8000
MTAAGRID_API_KEY=<key> docker compose -f docker-compose.prod.yml logs --since 24h app | grep -E '"level": "(ERROR|CRITICAL)"' | tail -20
```

Expected: liveness OK, readiness OK, kill switch *released*, live trading
*locked*, market data fresh or explicitly `synthetic`.

---

## 2. Emergency stop (kill switch)

```bash
KEY=<api-key>
curl -fsS -X POST http://127.0.0.1:8000/api/autotrader/halt \
  -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"reason": "operator: <why>"}'
```

* The switch is **persisted**: it survives a restart and can be engaged before
  any broker is connected.
* New orders and new paper positions are refused; **protective management keeps
  working** (break-even, trailing, partial close, time exit).
* Existing positions are *not* closed automatically. Closing is a deliberate
  action:
  ```bash
  curl -fsS -X POST http://127.0.0.1:8000/api/autotrader/protect \
    -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '{"broker": "mt5"}'
  ```
* Releasing requires the typed mode name (`demo`) and an armed layer:
  ```bash
  curl -fsS -X POST http://127.0.0.1:8000/api/autotrader/release \
    -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '{"confirmation": "demo"}'
  ```

If the API is unreachable, stop the process — the persisted switch stays engaged
and the next start will come up halted.

---

## 3. Triage table

| Symptom | Check | Action |
|---|---|---|
| `/ready` returns 503 | `checks.database` | DB down: `docker compose ps`, `logs db`, restart `db`; the app keeps serving 503 until it recovers |
| `ready` OK but `market_data.fresh=false` | provider/quality | Trading is blocked by `DATA_FRESH`. Investigate the feed; do **not** switch to synthetic to "fix" it |
| `kill_switch.halted=true` unexpectedly | runbook §2, `execution_control` row | Confirm whether an operator halted it; release only with the typed confirmation |
| `kill_switch.available=false` | database/table | `alembic upgrade head`; the engine is halted by design while the state is unknown |
| Broker shows disconnected | `/api/autotrader` → `brokers` | `POST /api/autotrader/connect`; check credentials/approval; a failed connect never falls back to another account |
| Orders rejected `RISK_LIMIT_BREACHED` | `/api/autotrader` → `risk`, `history` | Expected behaviour; see which limit in the ledger `message` |
| Engine row reads `BLOCKED` (state `STOPPED`, want `RUNNING`) | `pause_reason` code and `/api/accounts/{id}/readiness` | Fix the named gate — Spotware orders-scope approval (`CTRADER_EXECUTION_ENABLED`), the MT5 bridge, or stored credentials — then press Start (or restart after changing deployment settings). No retry is attempted automatically and no order path is affected |
| `RATE_LIMITED` responses | client behaviour | Back off; the dashboard is not designed for polling loops |
| Repeated `IntegrityError` in logs | should be fixed | Verify the conflict-safe insert is deployed (post-remediation builds) |
| Notifications silent | `notifications.enabled` in `/api/status` | Unset token/chat id is a valid state; test with a deliberate kill switch |
| Console shows "Safety posture unavailable" | `/api/status` from the browser host | Either the API is down or the tab needs the API key; the banner is fail-closed by design |
| `/` still shows the old dashboard | was the bundle built? | `cd frontend && npm ci && npm run build`, then reload; `/app` explains this when the bundle is missing |
| Console prompts for a key after a restart | key is stored per tab | Expected: `sessionStorage` is intentionally not persistent |

---

## 4. Restart procedure

```bash
cd /opt/mtaagrid
./scripts/backup_db.sh
docker compose -f docker-compose.prod.yml restart app
curl -fsS http://127.0.0.1:8000/ready | python3 -m json.tool
```

After a restart: the kill switch and the day's trade counter are **restored**.
If the switch was engaged before the restart, it is still engaged. Nothing is
re-armed automatically.

---

## 5. Backup and restore

```bash
./scripts/backup_db.sh                                  # auto-detects PG/SQLite
./scripts/restore_db.sh --verify backups/<file>.sql.gz  # integrity only
./scripts/restore_db.sh --yes --force backups/<file>.sql.gz
```

* The restore refuses to run while the app is up unless `--force` is given, and
  always writes a `pre-restore-*.db` copy first.
* For PostgreSQL, a plain `pg_dump` restore is printed as a manual command: it
  is never automated blindly.
* Retention is the operator's policy; a 30-day rotation is reasonable.

### Environment snapshots (they hold credentials)

Every rewrite of the deployment environment file (`scripts/declare_live_transport.py`,
`POST /api/deployment/mt5-transport`) leaves a timestamped copy under
`backups/<stamp>/.env.<label>` — the **whole** file, tokens included, and earlier
phases left hand-made `.env.<topic>.bak` copies beside them. `backups/` is
git-ignored, so nothing reaches the repository, but the copies are plaintext on
disk and a plain `rm` leaves them recoverable.

```bash
./scripts/prune_env_backups.py                      # report only (default)
./scripts/prune_env_backups.py --keep 1 --apply     # shred all but the newest
./scripts/prune_env_backups.py --all --apply        # shred every snapshot
```

* `--check` is the default and removes nothing; the exit code is `1` when
  snapshots exist **outside** the retention window (i.e. `--apply` has work to
  do), so a cron job can tell "work to do" from "clean" while still knowing that
  snapshots exist. `--json` reports `found` / `selected` / `kept`.
* Retention keeps the newest `--keep` copies (default 2) as a rollback point and
  shreds the rest with `shred --remove --zero`; without `shred` it falls back to
  an unlink and says so.
* Only regular `.env*` files inside the backups directory are eligible: database
  dumps, drill directories and the live `.env` are never touched, and a path
  resolving outside the root is refused.
* The output names files, sizes, modes and credential **key names** — never a
  value. Snapshots are written `0600` (`app/deployment/env_file.py`).
* The live `.env` itself is the source of truth; these copies are only a
  rollback aid, which is why retaining two is enough.

Scheduled as a check (it reports; it never shreds):

```bash
sudo cp deploy/systemd/mtaagrid-env-prune.service deploy/systemd/mtaagrid-env-prune.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now mtaagrid-env-prune.timer

systemctl list-timers mtaagrid-env-prune.timer    # when it next runs
systemctl status mtaagrid-env-prune.service       # the last finding
```

* Mondays 03:30 with `Persistent=true`, so a host that was down still runs the
  check when it returns.
* The unit runs `--check` only and is `ProtectSystem=strict` with
  `ReadOnlyPaths=/opt/mtaagrid/backups`: the schedule *cannot* destroy anything,
  even if it is edited wrongly. Exit `1` marks the unit failed — that is the
  signal — and the journal lists paths and credential **key names**, never a
  value. Shredding stays a deliberate `prune_env_backups.py --apply` from a shell.
* Compose deployment (no systemd on the box): run the same check against the
  container, or on the host against the mounted directory:

  ```bash
  docker compose -f docker-compose.prod.yml exec -T api \
      python scripts/prune_env_backups.py --check
  ```

* **The finding is also on the health check.** `scripts/healthcheck.sh` runs the
  same check first, before it touches the network, and prints it beside the kill
  switch and the live-trading posture:

  ```
  secrets:   OK (2 snapshot(s) under backups/ | 0 pending prune | 2 kept for rollback)
  secrets:   REVIEW (run scripts/prune_env_backups.py --apply)
  ```

  A pending finding contributes to the script's exit `1` (degraded) — so a
  monitoring loop that already calls the health check covers this too, with or
  without systemd. It reports; it never shreds.

---

## 6. Logs and correlation

Every request has an `X-Request-ID` (supplied or generated) that appears in each
structured log line and in the response header:

```bash
docker compose -f docker-compose.prod.yml logs app | grep '"request_id": "<id>"'
```

Useful events: `startup`, `shutdown`, `http_request`, `auth_failed`,
`rate_limited`, `order_submitted`, `kill_switch`, `kill_switch_restored`,
`control_state_unavailable`, `trade_counter_unavailable`, `readiness_failed`,
`market_data_failures`, `paper_positions_opened`, `paper_trades_closed`.

Secrets are scrubbed by a logging filter; if you ever see a token in a log,
treat it as a security incident, rotate it and file a bug.

---

## 7. Metrics

`GET /metrics` (no identifiers, no balances):

* counters — `startups`, `shutdowns`, `orders_submitted`, `risk_rejections`,
  `market_data_failures`, `broker_connect_failures`, `kill_switch_engaged`,
  `kill_switch_released`, `paper_positions_opened`, `paper_trades_closed`,
  `unhandled_errors`;
* gauges — `ready`, `kill_switch_halted`, `kill_switch_available`,
  `live_trading_authorised` (must be `0`).

Alert if `live_trading_authorised=1` (never expected), `ready=0` for > 2 min, or
`kill_switch_available=0`.

---

## 8. Security incidents

| Event | Immediate action |
|---|---|
| API key leaked | Generate a new key → set `API_KEY`, move the old one to `API_KEY_PREVIOUS` → restart → clear `API_KEY_PREVIOUS` once clients are updated. Rotate broker tokens too if the surface could reach them |
| Unexpected `auth_failed` burst | Block the source at nginx/ufw; confirm `RATE_LIMIT_ENABLED=true` |
| Broker credential leak | Revoke at the broker first, then update `.env.production` and restart. Do not paste credentials into a chat or issue |
| Unknown process connecting to the broker | Engage the kill switch, stop the app, audit `execution_records` and `tracked_positions` |

---

## 9. Change control

1. Change on a branch; run the full suite (`pytest -q`) — it must stay green.
2. Any risk-limit loosening needs a written decision and a test update.
3. Any new endpoint: decide its authentication class, add it to
   `docs/SECURITY_MODEL.md`, add a test.
4. Take a backup before a migration; run `alembic upgrade head` in staging first.
5. Never enable live trading as part of a routine change.

---

## 10. Contact and escalation (fill in per deployment)

| Role | Name | Contact |
|---|---|---|
| Primary operator | | |
| Broker relationship | | |
| Hosting provider | | |
| Security owner | | |

Escalation order for a suspected unauthorised trade: kill switch → stop the app
→ preserve logs and the database → broker support → post-incident review.
