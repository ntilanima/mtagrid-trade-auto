# MtaaGrid Auto — Engineering Constitution

This document is the binding contract for every change to this repository. It was
written after the repository audit (see `docs/ARCHITECTURE_AUDIT.md`) because the
project rules require that implementation is checked against a written
constitution. If a change contradicts a rule here, the change is wrong — or this
file is amended first, in the same commit, with the reason.

The product whitepaper (`docs/WHITEPAPER.md`) describes *what* the platform is.
This file describes *what must always remain true*.

---

## Article 1 — Money safety is a backend property  *(amended v1.2 — see AM-1, AM-2)*

1. A live order may exist **only** while every condition in this table is true
   at the moment of submission. They are implemented once, in
   `Settings.live_trading_permitted`, and every gate calls it — no layer
   re-implements the list, and no layer may weaken it.

   | # | Condition | Setting / record |
   | --- | --- | --- |
   | 1 | The process is not a development or test process | `APP_ENV` ∈ `{staging, production}` |
   | 2 | The deployment deliberately permits real money | `LIVE_TRADING_ENABLED=true` |
   | 3 | The execution layer is on | `EXECUTION_LAYER_ENABLED=true` |
   | 4 | The execution environment is live | `EXECUTION_ENVIRONMENT=live` |
   | 5 | The exact typed acknowledgement is present | `LIVE_TRADING_ACKNOWLEDGEMENT` equals the documented phrase |
   | 6 | The API is authenticated | `API_AUTH_ENABLED=true` with a key of legal length |
   | 7 | The dead research switch is off | `EXECUTION_ENABLED=false` |
   | 8 | **That account** is authorised, with actor and timestamp | `trading_accounts.live_trading_authorised` |
   | 9 | That account runs live | `execution_mode=live` |
   | 10 | The kill switch is released and the daily counters are intact | `execution_control` (durable) |

   Any condition that is false refuses the submission with a stable code. None
   of them is inferred from a previous success ("it worked last time" is not a
   condition), from a request body, from a strategy or from an AI response.

2. The frontend is never the enforcement point. A browser control may only
   *request*; the server decides. Any button that appears to authorise
   something the server will refuse must be labelled as a request. **No browser
   control, and no editable configuration key, exists for conditions 1–7.**

3. `EXECUTION_ENABLED=true` remains a refused value at validation
   (`app/config.py`). It is the retired *research* switch and is not the
   execution layer's permission; `EXECUTION_LAYER_ENABLED` is. Keeping it
   refused preserves a second, independent "off" that no feature owns.

4. The **production gate** is not negotiable: with `APP_ENV` ∈
   `{development, test}` live trading is impossible regardless of every other
   flag. A development laptop must not be able to place a real order by
   accident, and the test suite must be able to assert live refusal.

5. `MT5_LIVE_TRADING_ENABLED=true` and `CTRADER_IS_DEMO=false` are accepted
   only while condition set 1–7 holds, and each additionally requires its own
   real-transport switch (`MT5_SIMULATED=false` with `MT5_ENVIRONMENT=live`;
   `CTRADER_EXECUTION_SIMULATED=false` with a live cTrader host). A broker that
   reports an environment different from the one the deployment declared is
   refused in both directions — a live account behind a demo host and a demo
   account behind a live declaration are equally refused.

   **(AM-2)** The MT5 *bridge* is a second, independent gate on the same
   decision. The Windows gateway carries its own `MT5_BRIDGE_ALLOW_LIVE`
   (default `false`); a live session request is refused by the gateway unless
   that switch is on **and** the terminal it opens reports a real account that
   matches the declared environment. The gateway never reads the application
   database, so it cannot grant an authorisation — it can only refuse one.
   Two operators, two switches, one decision: the Ubuntu deployment decides
   *policy*, the Windows host decides *whether it will carry it out*.

6. A restart must never re-arm trading. Kill-switch and daily counters are
   durable (`execution_control`), and live authorisation is per account, stored
   with an actor and a timestamp, never inferred from "it worked last time".
   Engines recovered after a restart come back `STOPPED`.

7. Every order is idempotent: `(broker, client_order_id)` is reserved before
   the broker is contacted. Tests must fail if that reservation is bypassed.

8. Simulated money is labelled. A paper fill, a synthetic candle and a
   hypothetical P&L are never presented as broker facts.

9. **Permanently absent, at every configuration** — funding, deposit,
   withdrawal and transfer of any kind; an HTTP order/modify/close route;
   webhook or CLI execution; and any code path that reads real-money
   permission from the database instead of the process environment. A database
   compromise must never be able to arm live trading.

10. **No broker is demo-only by construction.** *(AM-2)* Both MT5 and cTrader
    must be able to place an order in `demo` **and** in `live`, and both must be
    able to read market data and account state for whichever environment the
    account declares. A hard-coded "refused: live is outside the scope" in an
    adapter is a defect, not a safety property: it blocks the funded account an
    operator registered without protecting it. Safety comes from the conjunction
    (1.1), the production gate (1.4), the broker transport switches (1.5) and
    the per-account authorisation (condition 8) — never from an adapter being
    unable to connect. Consequently `TRADING_MODE` may be `live`, and the
    signal-to-order driver may run on a live account under the same conjunction.

11. Read-only access is not a money action, but it is still environment-honest.
    *(AM-2)* A market-data or account read may reach a live broker **without**
    the money conjunction, because it places no order; it may **not** be
    performed through a host or a session that disagrees with the declared
    environment. Reads never satisfy, and never stand in for, an execution
    authorisation.

## Article 2 — Independence of accounts and engines

1. One trading account has exactly one engine, and an engine has exactly one
   account (`trading_engine_records.account_id` is unique).
2. Engines do not share mutable state. No global "current account", no shared
   position list, no shared risk budget. An exception in one engine must be
   contained by that engine's supervisor.
3. Demo and live are separate identities: separate credentials, separate
   sessions, separate orders, separate utilisation. A demo session may never
   satisfy a live requirement, and vice versa.
4. Adding an account is a data operation (API/UI), never a code change.
5. Account entities carry an owner scope. Cross-scope access returns "not
   found", never a partial payload.
6. **Every account must be registered.** *(AM-4)* A broker session may be
   opened **only** for a `trading_accounts` row, with that row's own encrypted
   credentials. The deployment environment is configuration, not an account: a
   cTrader account id, an access token or an MT5 login in `.env` never
   identifies the account a console or an engine trades. Consequences:
   * the Automated Trading console and the engine default adapters resolve
     their adapters through `app.execution.account_sessions`, which refuses with
     `ACCOUNT_NOT_REGISTERED` when no eligible account exists and
     `ACCOUNT_AMBIGUOUS` when several do and the caller named none — it never
     picks one;
   * a retired (`deleted`) row, a disabled account, a `paper`/`disabled`
     execution mode and an account without stored credentials are reported as
     not executable, by name, rather than silently swapped for a session built
     from the environment;
   * every session reports *which* registered account it holds
     (`account_sources`), so money on screen always has a row behind it.
   This forbids an adapter source; it does not grant an authorisation. The
   conjunction (1.1), the production gate (1.4), the per-account live
   authorisation (condition 8), the risk gate, the kill switch and the ledger
   still decide at submission time.

## Article 3 — Configuration is data, not source code

1. Ordinary operational settings (risk limits, strategy parameters, symbols,
   schedules, notification routing, worker intervals) are database-backed and
   editable from the frontend.
2. The `.env` file holds only bootstrap and infrastructure secrets: database
   URL, credential encryption key, initial API key, deployment identity.
3. Safety ceilings stay in the environment. A database compromise must not be
   able to arm execution; therefore no execution-authorising key exists in the
   editable schema (`app/runtime_config/schema.py`).
4. Every write is validated server-side, versioned, attributed to an actor and
   reversible. A rollback writes a new revision; history is never rewritten.
5. Configuration precedence is explicit and reported: global → broker →
   account → engine → strategy. A lower layer overrides a higher one, and the
   API returns *which* layer supplied each effective value.
6. Hot reload is used where safe (strategy, risk, symbols, schedules). Changes
   that need a new connection or process say so ("restart required",
   "reconnect required") instead of pretending they applied.

7. **(AM-3) One browser-writable exception exists, and it is narrow.** An admin
   may rotate the deployment's *infrastructure* secrets — the notification and
   verification bot token, the chat ids, the cTrader OAuth id and tokens — from
   the console (`POST /api/deployment/secrets` →
   `app/deployment/env_secrets.py`). It is safe because it inherits every rule
   above instead of replacing one:

   * the values are **write-only**: no endpoint returns one, only a SHA-256
     fingerprint and a last-four hint;
   * the key set is an **allowlist**; a key outside it is refused with a reason,
     never appended;
   * the keys that decide whether real money can move (conditions 1–7 of
     Article 1) and the bootstrap roots that would let a session mint its own
     authority (`API_KEY`, `AUTH_JWT_SECRET`, `CREDENTIAL_ENCRYPTION_KEY`,
     `DATABASE_URL`) are refused **by name**, and a test asserts the file is
     unchanged after every attempt;
   * the write is the same atomic, timestamped-backup writer the CLI uses, it is
     audited with actor and fingerprints, it announces itself and the answer says
     `restart_required` — because a process setting cannot change underneath
     itself.

   This does not weaken 3.3: nothing added here can arm execution, and the
   conjunction still decides every order.

## Article 4 — Honesty about integrations

1. No fabricated broker capability. If an adapter cannot do something, it
   raises or reports `unsupported`; it never returns a plausible-looking value.
2. Unknown is a state. `None` means "not reported", never `0.0`. This applies
   to commission, swap, margin and equity sources.
3. A connection test is not execution authorisation, and both facts are
   reported separately.
4. MetaTrader 5 does not run natively on Linux. The Windows gateway is a
   separate service and it is the **production MT5 transport**, not a demo
   fixture: it must be able to carry a live session when its own
   `MT5_BRIDGE_ALLOW_LIVE` permits one and the terminal it opened proves the
   declared environment. The Linux backend must still work without the gateway
   (paper, synthetic and cTrader paths never depend on it). *(AM-2)*
5. Do not claim a broker integration works until it has been exercised against
   a real demo account, and record the evidence in `docs/`.

## Article 5 — Operational durability

1. PostgreSQL is the authoritative store in production; SQLite is a
   development convenience. Every schema change ships as an Alembic migration
   that runs on both.
2. State that decides whether money can move is durable (kill switch, trade
   counters, live authorisation, engine registration).
3. Startup reconciles before it trades: a worker that restarts re-reads broker
   positions and orders instead of assuming its in-memory view.
4. Failures are structured, correlated (`X-Request-ID`) and never swallowed. A
   background loop records its last error and keeps running.
5. Secrets are encrypted at rest, redacted in logs and absent from API
   responses. The encryption key never leaves the environment.

## Article 6 — Change discipline

1. Never delete working functionality without a documented reason in the same
   commit.
2. One milestone per commit series. No unrelated unfinished work mixed in.
3. Every milestone ends with: migrations applied, tests green, docs updated, a
   security review note, and a rollback point.
4. Tests may use mocked brokers; they may never submit a real-money order.
5. A feature is complete when the backend enforces it, the API exposes it, the
   UI can operate it and a test proves it. A screen alone is not a feature.

---

## Enforcement map

| Rule | Enforced in | Proven by |
| --- | --- | --- |
| Live trading is a conjunction, not a switch | `app/config.py:live_trading_permitted`, `app/execution/authorisation.py` | `tests/test_live_enablement.py`, `tests/test_authorisation.py`, `tests/test_safety.py`, `tests/test_engine_factory.py` |
| Live trading impossible in development/test | `app/config.py:LIVE_ENVIRONMENTS`, `live_blocking_reasons` | `tests/test_live_enablement.py` |
| Per-account live authorisation gates adapters | `app/accounts/session_service.py`, `app/engines/factory.py`, `app/broker/mt5_account.py` | `tests/test_live_enablement.py`, `tests/test_accounts.py` |
| A broker's reported environment must match the declaration | `app/broker/ctrader_account.py`, `app/broker/mt5_account.py`, `bridge/mt5_bridge/terminal.py` | `tests/test_live_enablement.py`, `tests/test_live_brokers.py` |
| Both brokers can trade demo **and** live; neither is demo-only in code | `app/config.py:mt5_connector_ready`, `app/broker/mt5_connection.py`, `app/broker/ctrader.py`, `app/execution/authorisation.py` | `tests/test_live_brokers.py` |
| An engine is wired to the broker in exactly the modes that may trade — and the readiness report asks the same question | `app/engines/wiring.py`, `app/engines/factory.py`, `app/engines/worker.py`, `app/broker/{ctrader_account_execution,mt5_account}.py` | `tests/test_engine_factory.py`, `tests/test_live_enablement.py` |
| The Windows gateway can only refuse a live session, never grant one | `bridge/mt5_bridge/settings.py:mt5_bridge_allow_live`, `bridge/mt5_bridge/accounts.py` | `tests/test_mt5_bridge.py` |
| `TRADING_MODE=live` is representable without weakening any gate | `app/config.py:ALLOWED_TRADING_MODES`, `live_blocking_reasons` | `tests/test_live_brokers.py` |
| No HTTP order/funding route at any configuration | `app/api/middleware.py`, `app/safety.py` | `tests/test_api.py`, `tests/test_safety.py` |
| No order route | `app/api/middleware.py`, `app/safety.py` | `tests/test_api.py` |
| Idempotent orders | `app/execution/state.py`, `app/execution/engine.py` | `tests/test_execution.py` |
| Durable kill switch | `app/execution/control.py` | `tests/test_execution_control.py` |
| Credential encryption | `app/credentials/cipher.py` | `tests/test_credentials.py` |
| Account isolation | `app/accounts/service.py` | `tests/test_accounts.py` |
| Every account must be registered: no session from the environment | `app/execution/account_sessions.py`, `app/execution/engine.py:build_adapters`, `app/api/routes_autotrader.py` | `tests/test_account_sessions.py`, `tests/test_autotrader_api.py` |
| Configuration precedence | `app/config_registry/service.py` | `tests/test_config_registry.py` |
| Per-account live authorisation | `app/accounts/service.py` | `tests/test_accounts.py` |
| Migrations on both engines | `migrations/versions/*` | `tests/test_migrations.py`, `scripts/verify_postgres.py` |
| One supervised worker per account | `app/engines/supervisor.py`, `app/engines/service.py` | `tests/test_engine_supervisor.py`, `tests/test_engine_service.py` |
| A fleet action is not a new authority (each engine still passes its own gates) | `app/api/routes_engines.py:bulk_control` | `tests/test_engines_api.py` |
| The console reports the live posture, it never restates it | `app/api/routes_system.py` (`live_trading`), `frontend/src/pages/*` | `tests/test_console_live_copy.py` |
| A user login cannot enable live trading | `app/security.py:AuthenticationMiddleware`, `app/config.py:live_trading_permitted` | `tests/test_console_auth.py`, `tests/test_auth_api.py` |
| A restart never re-arms trading | `app/engines/service.py:recover` | `tests/test_engine_service.py` |
| Sizing from broker facts | `app/risk/account_sizing.py` | `tests/test_account_sizing.py` |
| Exposure caps in notional | `app/risk/exposure.py` | `tests/test_exposure.py` |
| Protective policies pause, never flatten | `app/engines/policies.py`, `app/engines/supervisor.py` | `tests/test_risk_policies.py`, `tests/test_engine_supervisor.py` |
| Per-account halt scope | `app/execution/account_engine.py`, `app/risk/account_state.py` | `tests/test_risk_api.py`, `tests/test_account_engine.py` |
| Loss limits measured from the day's opening balance | `app/risk/account_state.py` | `tests/test_account_daily_state.py` |
| A dashboard never opens a broker session | `app/command_centre/service.py`, `app/execution/history.py` | `tests/test_command_centre.py` |
| Unknown profit is never a zero | `app/analytics/ledger.py` | `tests/test_analytics_performance.py` |
| Notifications are outbound-only and never affect trading | `app/observability/notifications.py` | `tests/test_notification_wiring.py` |
| Checking the alert wiring cannot message a chat | `app/api/routes_command_centre.py` | `tests/test_command_centre.py` |
| One engine cannot crash another | `app/engines/runner.py`, `app/engines/process.py` | `tests/test_engine_process_mode.py` |
| A child refuses to trade without operator intent | `app/engines/runner.py` | `tests/test_engine_process_mode.py` |
| Deployment readiness is measured, not claimed | `app/deployment/preflight.py`, `scripts/preflight.py` | `tests/test_deployment.py` |
| Recovery and live refusal are drilled, not asserted | `scripts/drill_recovery.py`, `scripts/verify_authorisation.py` | run before each release |

Amendments to this constitution require: the diff, the reason, the tests that
still hold, and a note in `docs/ARCHITECTURE_AUDIT.md` under "Decision log".

---

## Amendment record

### AM-1 — Live trading, MT5 live and cTrader live become *possible* (2026-12-06)

**Reason.** The product is being taken to production. A constitution that says
live trading is *unrepresentable* blocks every production deployment: an
operator cannot trade the account they funded, and MT5/cTrader live remain
unreachable code paths even when the operator holds real credentials and a
licence. "Impossible" was the correct posture for a research build; it is the
wrong posture for a production build. What must remain is not impossibility but
**non-accidentality**.

**What changed (diff).**

1. Article 1.1 replaced: the single sentence that enumerated "all true" became
   a ten-row conjunction implemented once, in `Settings.live_trading_permitted`.
2. Article 1.3 reworded: `LIVE_TRADING_ENABLED` is no longer refused; the
   retired research flag `EXECUTION_ENABLED` still is.
3. Article 1.4–1.5 added: the production gate (`APP_ENV`) and the two
   broker-specific live switches with their real-transport requirements, plus
   the symmetric environment-mismatch refusal.
4. Article 1.9 added: the permanently absent list is now explicit (funding,
   HTTP order routes, webhook/CLI execution, DB-derived permission).
5. Enforcement map: the "Live trading locked" row was replaced by five rows
   that name what is enforced and by which test.

**What did not change.** The frontend is still not the enforcement point;
`EXECUTION_ENABLED` is still refused; every order is still idempotent; the kill
switch and daily counters are still durable; a restart still never re-arms
trading; simulated money is still labelled; no funding capability exists;
credentials are still encrypted and never returned; no HTTP order route exists.

**Tests that must still hold.** `tests/test_safety.py` (except the two tests
that asserted live was *unrepresentable*, rewritten to assert it is
*conditioned*), `tests/test_authorisation.py`, `tests/test_api.py` (the order
and funding paths still 403), `tests/test_execution.py` (idempotency), and the
whole suite. New coverage: `tests/test_live_enablement.py` asserts each of the
ten conditions individually, that a missing one refuses, and that the full set
permits — for MT5 and for cTrader.

**Residual risk accepted.** A deployment that sets all ten conditions can lose
real money. That is the operator's explicit, typed decision, recorded per
account with an actor and a timestamp, and reversible by revoking that account.

### AM-2 — MT5 **on** and cTrader **on**: both brokers are production surfaces (2026-12-06)

**Reason.** AM-1 made live trading *representable* at the configuration layer,
but four adapter-level refusals still made it *unreachable* in practice, and a
production deployment could not be run with either broker actually on:

1. `bridge/mt5_bridge/accounts.py` refused `environment="live"` in the session
   request itself ("live MT5 accounts are locked in this build"), and
   `bridge/mt5_bridge/terminal.py` re-verified *demo* before every order. The
   Windows gateway — the only way this Linux backend can reach MT5 at all —
   therefore could not carry a live account.
2. `app/broker/mt5_connection.py` refused any `MT5_ENVIRONMENT` other than
   `demo` and refused `MT5_LIVE_TRADING_ENABLED` outright, so the documented
   live route through `/api/mt5` was dead code even when the conjunction held.
3. `app/broker/ctrader.py` (`CTraderReadOnlyProvider`) refused a live account
   with "live accounts are outside the safety scope", so a live cTrader account
   could not read its own trendbars.
4. `app/config.py` refused `TRADING_MODE=live` and refused the signal-to-order
   driver on a live account (`"CTRADER_DEMO_AUTOTRADE_ENABLED is demo-only"`),
   so a production deployment could not describe itself as live or run the
   autotrader against a funded account.

That was the right posture for a research build. It is the wrong posture for a
production one: "locked" is not a safety property, it is a missing feature that
the operator cannot override even after making all ten decisions deliberately.
This amendment makes both brokers first-class in both environments and moves the
safety where it belongs — into the conjunction, the production gate, the
per-broker transport switches, the gateway's own switch, and the per-account
authorisation.

**What changed (diff).**

1. Article 1.5 gained the AM-2 paragraph: the MT5 gateway carries
   `MT5_BRIDGE_ALLOW_LIVE` (default `false`) and can only *refuse* a live
   session; it cannot grant one, because it cannot read the account record.
2. Article 1.10 added: no broker is demo-only by construction; a hard-coded
   live refusal in an adapter is a defect. `TRADING_MODE` may be `live`, and the
   signal-to-order driver may run live under the conjunction.
3. Article 1.11 added: a read may reach a live broker without the money
   conjunction (it places no order) but never through an environment that
   disagrees with the declaration.
4. Article 4.4 reworded: the Windows gateway is the production MT5 transport,
   not a demo fixture, and must be able to carry a live session.
5. Enforcement map: four rows added naming the code and the tests.
6. Code: `app/config.py` (`ALLOWED_TRADING_MODES` + `live`, the driver's live
   branch, `CTRADER_AUTOTRADE_ENABLED` alias), `app/execution/authorisation.py`
   (`permits_broker("ctrader")` accepts a live account when `live_allowed`),
   `app/broker/ctrader.py`, `app/broker/mt5_connection.py` (tenth state
   `LIVE_VERIFIED`, live connect behind the conjunction),
   `bridge/mt5_bridge/{settings,accounts,terminal}.py` (gateway switch, live
   session requests, symmetric environment verification),
   `app/broker/mt5.py` (a verified live account is healthy, not
   `live_account_refused`, when the deployment permits live),
   `scripts/verify_ctrader.py` (live reads verified, not refused).

**What did not change.** The ten-condition conjunction is untouched and is still
the single implementation in `Settings.live_trading_permitted`; live trading is
still impossible under `APP_ENV=development|test`; every order is still
idempotent; the kill switch, daily counters and per-account authorisation are
still durable; a restart still never re-arms trading; simulated money is still
labelled; **no funding capability and no HTTP order route exist**; credentials
are still encrypted, never returned and never logged; a broker whose reported
environment disagrees with the declaration is still refused in both directions.

**Tests that must still hold.** `tests/test_live_enablement.py` (all ten
conditions and the production gate), `tests/test_authorisation.py`,
`tests/test_execution.py` (idempotency), `tests/test_api.py` (order and funding
paths still 403), `tests/test_mt5_connection.py` (an *unpermitted* live
environment is still refused; the state vocabulary grew from nine states to ten
with `LIVE_VERIFIED`), `tests/test_mt5_bridge.py` (a live session request is
still refused unless the gateway permits it). New coverage:
`tests/test_live_brokers.py` asserts that each broker is reachable in both
environments, that each refusal that remains is the conjunction and not the
adapter, and that a forged configuration still fails closed.

**Residual risk accepted.** Two switches now have to be flipped by two operators
on two hosts (`LIVE_TRADING_ENABLED` … on Ubuntu, `MT5_BRIDGE_ALLOW_LIVE` on
Windows) before an MT5 live order can exist. That is deliberate: it is the
residual risk that a single compromised host cannot spend money on its own.

### AM-4 — Every account must be registered (2026-12-07)

**Reason.** The Automated Trading console showed a funded cTrader demo account
(balance `997.86`, masked `****6696`) that the operator had never added: the
connect flow built `CTraderExecutionAdapter(settings)` straight from
`CTRADER_ACCOUNT_ID` / `CTRADER_ACCESS_TOKEN` in `.env`, and
`app/execution/engine.py:build_adapters` did the same for both brokers. The
registry row for that account had been retired days earlier, so the panel was
holding a session and displaying money for an account the registry said no
longer existed. Article 2.4 ("adding an account is a data operation") and
Article 4.3 ("a connection test is not execution authorisation") were both
satisfied on paper while the console did the opposite in practice.

**What changed (diff).**

1. Article 2.6 added: a session may exist only for a registry row, with that
   row's credentials; the environment never supplies account identity.
2. `app/execution/account_sessions.py` (new): `resolve()`, `executability()`,
   `registry_report()`, `build_registered_adapters()` — one implementation of
   *whose* adapter is built, with stable refusal codes
   (`ACCOUNT_NOT_REGISTERED`, `ACCOUNT_NOT_EXECUTABLE`, `ACCOUNT_AMBIGUOUS`,
   `ACCOUNT_BROKER_MISMATCH`, `ACCOUNT_REGISTRY_UNAVAILABLE`).
3. `app/engines/factory.py`: the per-account gate is now the public
   `build_execution_adapter` (`_execution_adapter` remains as the same-object
   alias the worker and its tests use), so the console and a supervised engine
   cannot diverge. A simulated cTrader session no longer opens a socket to
   "discover" symbols it already knows.
4. `app/execution/engine.py:build_adapters` builds from the registry.
5. `app/api/routes_autotrader.py`: `connect` accepts an optional `account_id`,
   refuses with the registry's code instead of `BROKER_NOT_CONFIGURED`,
   `/brokers/health` reports `no_registered_account` rather than probing a
   phantom account, and `GET /api/autotrader` gained `registration` and
   `account_sources`. `controls.connect` is withdrawn when no eligible account
   exists, and `control_reasons.connect` says so.
6. Console: an account picker for Connect, an *Account registry* card, and the
   registered account named on each broker balance.
7. Enforcement map: one row added.

**What did not change.** The ten-condition conjunction, the production gate, the
per-account live authorisation, the risk gate, idempotency, the durable kill
switch, credential encryption, the absence of an HTTP order route and of any
funding capability, and the rule that simulated money is labelled.

**Tests that must still hold.** `tests/test_engine_factory.py` (the adapter gate
for demo and live), `tests/test_execution.py` (idempotency),
`tests/test_live_enablement.py` (the conjunction), `tests/test_safety.py`, and
the whole suite. New coverage: `tests/test_account_sessions.py` (resolution,
refusal codes, ambiguity, the panel report) and seven cases in
`tests/test_autotrader_api.py` asserting that a deployment with no registered
account cannot connect, that the session names the account it holds, and that a
`CTRADER_ACCOUNT_ID` in `.env` is warned about and never traded.

**Residual risk accepted.** An operator who wants a demo session must now
register the account first — one extra step, and the reason the panel can no
longer show an account that does not exist.


