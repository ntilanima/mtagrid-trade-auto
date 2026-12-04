# M7 — Production deployment and extended demo operation

**Status:** implemented and tested. No commit was made, as instructed.

M4, M5 and M6 each ended with the same sentence: *no broker has been driven yet*.
M7 cannot fix that without an operator, so it does the two things that **can** be
done without one, and it stops over-claiming:

1. **process-per-engine isolation is real** — the promise M4 deferred, now shipped
   and switchable (`ENGINE_RUNNER=process`);
2. **recovery and authorisation are proven by drills** an operator can run in
   seconds, not asserted in prose;
3. **readiness is a report, not a checklist** — one source of truth shared by the
   API, the terminal and the container entrypoint.

---

## 1. Process-per-engine

```
API process                          child process (one per engine)
-----------                          ------------------------------
start_engine  ── transition STARTING, desired=RUNNING, clear owner ──►
              ── spawn: python -m app.engines.runner --engine <id> ──►
                                     refuses unless desired_state == RUNNING
                                     claims owner (host:pid)
                                     worker.startup() → reconcile the book
                                     loop: re-read the record, tick, heartbeat
              ◄── the record is the only control channel ──
pause/stop    ── desired_state=PAUSED/STOPPED, then SIGTERM ──────────►
                                     exits, closes the session, never a position
```

* **One process per account.** A segfault, an OOM kill or a broker library that
  corrupts memory costs exactly one account. The API keeps serving.
* **The database is the control channel.** The child re-reads `desired_state` every
  loop, so a stop written by the API is honoured even if the signal is lost, and a
  stale launch cannot start trading (it refuses unless the operator asked for
  `RUNNING`).
* **A child that exits on its own is an error, not a stop.** The supervisor's
  watcher records `ERROR`, the exit code and an `engine_error` notification.
* **Policies still pause and halt.** The child uses the same
  `app.engines.control.apply_policy_stop`, so a policy writes `PAUSED`, halts the
  account scope and exits — no duplicated rule.
* **Shutdown covers children.** `stop_engine` and `emergency_stop` terminate the
  child (SIGTERM, then SIGKILL after `ENGINE_PROCESS_STOP_SECONDS`) and release the
  record; the API's own shutdown stops every child it started.

The default stays `thread` so a developer's laptop and every existing test behave
exactly as before; `docker-compose.prod.yml` and the systemd template set
`ENGINE_RUNNER=process`.

Two operations only make sense where the worker lives:

| Request | Thread mode | Process mode |
| --- | --- | --- |
| `POST /api/engines/{id}/reconcile` | re-reads the book in the API | `409 ENGINE_PROCESS_MODE` — restart the engine or use the account endpoint |
| tick in `run_once` (API/tests) | yes | `409 ENGINE_PROCESS_MODE` |

---

## 2. Readiness: one report, three consumers

`GET /api/deployment/readiness`, `scripts/preflight.py` and the container/systemd
entrypoint all call `app.deployment.preflight.report()`.

| Check | What it proves | Severity |
| --- | --- | --- |
| `database` | the configured database answers; SQLite is refused in production | fail |
| `migrations` | the schema is at the code's Alembic head (a bootstrap-managed dev DB is a warning) | fail |
| `environment` | app env, trading mode, live trading locked | ok |
| `api_authentication` | anonymous control surface is refused in staging/production | fail / warn |
| `credential_encryption` | a Fernet key exists for stored broker credentials | warn |
| `kill_switch` | the durable switch is readable (an unreadable switch fails closed) | fail |
| `engine_isolation` | thread vs process supervision, with the switch named | warn |
| `mt5_gateway` / `ctrader_oauth` | the integration each configured account needs | warn |
| `console_build`, `api_docs` | the console is built; docs exposure matches the environment | warn |

`ready` is false only when a check failed. Warnings are capabilities, not failures —
and each one carries the exact variable to set.

---

## 3. Drills (operator evidence, no broker needed)

| Script | Proves | Exit |
| --- | --- | --- |
| `scripts/drill_recovery.py` | a restart closes running engines and clears their intent; the global and account halts survive; a second owner is refused; a recovered engine cannot restart itself | 0 / 1 |
| `scripts/verify_authorisation.py` | settings refuse `LIVE_TRADING_ENABLED`/`EXECUTION_ENABLED`; the resolved authorisation denies live and both brokers; both adapters refuse a live account; no route matches a forbidden segment; the middleware returns 403 | 0 / 1 |
| `scripts/verify_postgres.py` | the whole migration chain runs on a scratch PostgreSQL database (M1) | 0 / 1 / 2 |
| `scripts/soak_demo.py` | N engines tick, one failure and one policy pause stay contained, heartbeats move, shutdown closes every session, memory stays flat | 0 / 1 |

The soak is deliberately labelled: it exercises **orchestration**, not a broker. Its
own run exposed two real bugs (a worker whose session was never closed when the loop
ended, and an interval floor that a drill could not lower), both fixed.


---

## 4. Deployment artefacts

| Artefact | Purpose |
| --- | --- |
| `deploy/systemd/mtaagrid-api.service` | hardened unit; `ExecStartPre` runs the preflight, so an unmigrated or anonymous deployment never starts |
| `deploy/systemd/mtaagrid-engine@.service` | one engine per unit (`mtaagrid-engine@<uuid>`) when the OS, rather than the API, should own the child |
| `docker-compose.prod.yml` | `ENGINE_RUNNER=process`, and the entrypoint migrates **then** preflights **then** starts uvicorn |
| `scripts/preflight.py` | the same report in a terminal; `--strict` also fails on warnings |
| `GET /api/deployment/info` | non-secret build facts for uptime and version-drift checks |

The systemd engine template is an *intent*, not an override: the child still refuses
to run unless `desired_state` is `RUNNING`, so enabling a unit cannot start trading.

---

## 5. Tests (28 new)

* `tests/test_engine_process_mode.py` (16): spawn/claim handoff, disabled account
  refusal, failed spawn, pause/stop/resume via the process runner, unexpected child
  exit → `ERROR`, tick/reconcile refusal, shutdown, status; and the child runner's
  own contract — refusal without intent, refusal when owned elsewhere, tick and exit
  on intent change, policy pause + account halt, worker failure → `ERROR`, missing
  record.
* `tests/test_deployment.py` (14): report shape and counts, bootstrap-managed dev
  database warning, live locked, kill switch read (not assumed), authentication and
  SQLite failures in production, broker integration warnings, credential warning,
  the readiness endpoint, the info endpoint leaking no secret, path naming, and the
  `ENGINE_RUNNER` switch (including an unknown value falling back to threads).

---

## 6. Honest limits

1. **Still no broker.** The drills prove *this platform's* rules, not a broker's
   behaviour. The first real demo session remains outstanding operator evidence.
2. **Process mode has not been soaked against real children on this workstation.**
   The supervisor side is tested with an injected process runner and the child's
   loop is tested in-process; the missing evidence is a long run of real child
   processes under load, which is what `ENGINE_RUNNER=process` on the target host is
   for.
3. **Readiness is a point-in-time report.** It is re-run on request and at start-up;
   it is not a continuous monitor. Use `/ready`, `/livez` and the healthcheck script
   for that.
4. **No TLS, firewall or host hardening is shipped here.** The reverse proxy
   configuration exists (`deploy/nginx.conf`) but the target-VPS steps are still an
   operator task, as `docs/PRODUCTION_READINESS_AUDIT.md` says.
5. **The soak is bounded by design** (seconds, not days) and covers orchestration
   only. A multi-day run belongs on the demo host with a real broker session.
6. **`api_docs` and `console_build` warnings are not failures**, because a staging
   box may legitimately serve docs and the Docker image always builds the console.
