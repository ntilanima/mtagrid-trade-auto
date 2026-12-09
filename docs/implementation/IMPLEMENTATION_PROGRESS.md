# Implementation Progress — MtaaGrid Auto

**Date:** 2026-12-08
**Current HEAD:** `dead42c` (5 commits ahead of audit commit `cd7c810`)
**Branch:** `feature/trading-governance`
**Safety posture at this checkpoint:** `TRADING_MODE=paper`, `LIVE_TRADING_ENABLED=false`,
`EXECUTION_ENVIRONMENT=demo`; the global emergency stop remains engaged. No live
authorisation, no live order, no broker session was opened by this work.

---

## Completed milestones

| Milestone | Status | Tests | Notes |
|---|---|---|---|
| M0 — Safety baseline | ✅ Complete | 9 + console | Paper-only enforced; label checked in the execution path; frontend derives from server |
| M1 — Execution governance | ✅ Complete | 37 | Ed25519 authorisation tokens; 12-check verifier; 19 refusal codes |
| M2 — LOGGER hardening | ✅ Complete (durable) | 22 | Hash-linked chain in `audit_chain` (0024); startup re-verification; audit failure blocks entries; protective close allowed |
| M3 — PORTFOLIO GUARD | ✅ Complete | 11 | Aggregate exposure; may reduce, never increase; unmeasured refuses |
| M4 — Agent contracts | ✅ Complete | 33 + 21 | Contracts, runner, boundary; agents now run as supervised stages |
| M5 — DATA GUARD | ✅ Complete | 32 | PASS/BLOCKED/ERROR/TIMEOUT; wired into worker |
| M6 — SCOUT / ANALYST / SKEPTIC | ✅ Complete (integration) | 21 | Evidence-driven agents; SKEPTIC veto blocks before risk; fail-closed errors/timeouts |
| M7 — SUPERVISOR | ✅ Complete | 14 + 6 | Cycle orchestration; sole issuer; wired into the live path |
| M9 — Intelligence & Operations pages | ✅ Complete | 14 + smoke | Four pages: Intelligence Desk, Trading Pipeline, System Health, Failure & Recovery |
| SEC-1 — scoped settings silent fallback | ✅ Resolved | existing | Registry failure is logged at ERROR and surfaced as `_error`; no silent fallback |
| SEC-2 — process-local rate limiting | ✅ Resolved | existing | Redis backend when configured; documented local fallback on outage |
| P1-5 — economic-events source | ✅ Complete (integration) | 10 | Real FMP calendar with caching, secret redaction and honest unavailability; synthetic/none remain explicit |
| P1-6 — CI/lint/types/coverage | 🟡 Partial | — | Workflow + config delivered; ruff/mypy unavailable offline |

---

## This delivery — M6 integration and a blank-console fix

### 1. Agents are wired into the supervised cycle

Before this change the agent package was inert: SCOUT/ANALYST/SKEPTIC existed, but no
trading cycle ever called them, and their placeholder implementations returned fabricated
entry/stop/target prices. That is now closed:

- `app/execution/supervisor.py` gained three **optional** stages, inserted between
  `proposal` and `risk`:

  ```
  data → proposal → scout → analyst → skeptic → risk → portfolio → authorisation → execution
  ```

  When the callables are not supplied the six-stage cycle is unchanged. When supplied, a
  `BLOCKED` verdict (veto), `ERROR` or `TIMEOUT` stops the cycle **before** the risk gate
  and before any token is minted.

- `app/intelligence/review.py` (new) builds one `AgentContext` from facts the worker
  already measured and runs the three agents through the existing `run_agent` contract.
  It imports no broker, execution or risk module (asserted by test).

- `app/engines/worker.py` builds the proposal from the strategy's own signal and the
  observations from the quote/risk context, then passes the three stages to the
  supervisor.

- `app/engines/factory.py` builds the reviewer only when
  `SUPERVISED_CYCLES_ENABLED=true` **and** `AGENTS_ENABLED=true`.

### 2. Agents no longer invent prices

| Agent | Before | After |
|---|---|---|
| SCOUT | returned a BUY plan at fixed 1.1000/1.0950/1.1100 | returns a `Discovery` of measured conditions (spread, volatility, session, quote age, events), or `SKIPPED` when nothing was measured. It has no price fields at all. |
| ANALYST | returned a fixed BUY plan | validates and forwards `context.proposal` (the strategy's plan). No proposal → `SKIPPED`, never a fabricated one. |
| SKEPTIC | warned on a fixed string | challenges the real proposal: reward/risk, spread, quote age, session, high-impact events, overconfidence. Vetoes fail closed. |

### 3. Fail-closed rules

| Situation | Result |
|---|---|
| SKEPTIC veto | cycle `blocked` at `skeptic`; no risk decision consulted; no token; no broker call |
| Agent `ERROR` | cycle `blocked` with the agent's code |
| Agent `TIMEOUT` | cycle `timeout`; no token |
| ANALYST/SKEPTIC `SKIPPED` (no opinion) | cycle `blocked` — silence is not approval |
| SCOUT `SKIPPED` | allowed: a scout may legitimately find nothing |
| Agents disabled | six-stage cycle, byte-for-byte unchanged |

### 3b. P1-5 — real economic calendar

`app/market_data/events.py` now ships two explicit providers:

- `FmpEconomicCalendarProvider` — a real Financial Modeling Prep
  `/stable/economic-calendar` client. Windowed requests, a 15-minute cache, UTC
  parsing, impact/currency normalisation, and rows without a currency dropped rather
  than guessed.
- `SyntheticEconomicEventsProvider` — deterministic demo data, labelled
  `source="synthetic"`, selected only by configuration.

Safety and honesty rules:

| Situation | Behaviour |
|---|---|
| Real provider with no key | `available=false`, reason `api_key_missing`; no network call; no synthetic substitute |
| HTTP error (e.g. 402 premium wall) | `available=false`, reason `http_error:402`; the URL/key never enters the status or log |
| Malformed payload | `available=false`, reason `invalid_response` |
| Calendar unavailable | SCOUT reports `EVENTS_UNAVAILABLE`; SKEPTIC adds `EVENT_DATA_UNAVAILABLE` as a **warning**, not a veto, so an outage does not block every trade or silently claim the calendar was clear |
| Real event within 24h | SCOUT reports `EVENT_RISK`; SKEPTIC vetoes with `HIGH_IMPACT_EVENT` when the currency matches the instrument |

The reviewer shares one provider between SCOUT and the context it records as evidence.
The engine factory builds it from `ECONOMIC_EVENTS_PROVIDER` / `ECONOMIC_EVENTS_API_KEY`.

**Verified:** parsing, caching, missing key, HTTP error, invalid payload, factory
selection, SCOUT `EVENT_RISK`, and unavailable-calendar visibility — all through
`httpx.MockTransport`; no network call was made.

### 4. Blank console fixed

The served `frontend/dist` bundle was **stale** (built 11:26, source edited 11:29). It
still contained the retired "Intelligence Desk" navigation entry, whose `Brain` icon was
never imported, so the built bundle threw `ReferenceError: Brain is not defined` and
rendered a blank page. Rebuilding from source removed the symbol and the two headless
render tests now pass. This is recorded as **D-5** in the discrepancy register.

---

## Changed files (this delivery)

| File | Change |
|---|---|
| `app/agents/contracts.py` | `Discovery` contract; `AgentContext.observations` / `.proposal`; `AgentRun.observations` |
| `app/agents/base.py` | advisory codes travel as observations, never as block codes |
| `app/agents/scout.py` | evidence-driven discovery; no fabricated proposal |
| `app/agents/analyst.py` | validates/forwards the strategy plan; never invents one |
| `app/agents/skeptic.py` | evidence-based challenge and veto |
| `app/agents/__init__.py` | exports `Discovery` |
| `app/intelligence/__init__.py` *(new)* | package export |
| `app/intelligence/review.py` *(new)* | agent review stages, fail-closed verdicts |
| `app/execution/supervisor.py` | optional scout/analyst/skeptic stages; `AGENT_STAGES` |
| `app/engines/worker.py` | `agent_reviewer`, `_agent_stages()` |
| `app/engines/factory.py` | builds reviewer when both switches are on |
| `app/config.py` | `AGENTS_ENABLED` (default false), `AGENT_TIMEOUT_SECONDS`; economic-calendar provider, key, URL, timeout, cache |
| `app/market_data/events.py` | real FMP provider + synthetic provider + factory |
| `app/intelligence/review.py` | provider injection; events and availability surfaced to agents |
| `app/agents/scout.py` | `EVENT_RISK`, `EVENTS_UNAVAILABLE`, cycle-time window |
| `app/agents/skeptic.py` | `EVENT_DATA_UNAVAILABLE` warning |
| `app/engines/factory.py` | builds the configured calendar provider for the reviewer |
| `tests/test_economic_events.py` *(new, 10)* | parsing, cache, failures, secret redaction, SCOUT surfacing |
| `.env.example` | documents both switches |
| `tests/test_agent_cycle.py` *(new, 21)* | agents, veto ordering, timeouts, worker integration, boundary |
| `frontend/dist/*` | rebuilt from current source (fixes D-5) |

## Tests run and results

| Check | Result |
|---|---|
| `tests/test_agent_cycle.py` | 21 passed |
| `tests/test_economic_events.py` | 10 passed |
| Focused governance suites (agents, supervisor, worker, authorisation, chain, portfolio, data guard, mode gate) | 151 + 21 + 10 passed |
| `tests/test_console_smoke.py` | 2 passed (after rebuild) |
| **Full suite** | **1,890 collected, 0 failed, exit 0** |
| `npm run build` | clean, 5.58 s |

No test was skipped, weakened or removed. No migration was created or executed; no
existing table was altered.

---

## Fifth delivery — four Intelligence & Operations pages

Exactly four pages were added to the existing console, with one backend read-model router
(`app/api/routes_operations.py`) and one read-only live channel (`/ws/operations`). No
second application and no duplicate services; the only schema change is the additive
incident/recovery migration `0022` and the agent-run migration `0023`.

| Page | Route id | Real source |
|---|---|---|
| Intelligence Desk | `#intelligence-desk` | process-wide agent run store, authority matrix |
| Trading Pipeline | `#trading-pipeline` | `execution_records` + `execution_events` + `signals` |
| System Health | `#system-health` | `/ready` checks, supervisor, scheduler, market data, brokers, metrics, economic calendar |
| Failure & Recovery | `#failure-recovery` | `notification_events` + execution errors + engine errors + calendar status |

Honesty rules applied:

- An agent with no run is **UNAVAILABLE**, never IDLE or healthy. Runs are durable
  in `agent_runs` (migration `0023`) and merged with this process's live memory; the
  desk reports whether history was readable rather than implying it.
- A pipeline stage with no execution event is **not_recorded**, not green. A rejected
  order never shows EXECUTOR or LOGGER completed.
- Overall health is **UNKNOWN** when it cannot be evaluated; UNKNOWN is never rendered
  as HEALTHY. CPU/memory/disk are shown as unavailable (no host exporter).
- The live channel is authenticated, read-only and sequence ordered. Credentials are
  offered in the WebSocket subprotocol, never the URL; a refusal closes with `4401` and
  is not retried. The client reconnects with exponential backoff, re-subscribes with its
  current filters, drops stale sequences and keeps REST polling as the fallback. Health
  reports the channel `HEALTHY` while a console is connected and `IDLE` otherwise.
- A failed socket read is an `error` frame, not a synthetic snapshot: a page keeps its
  last good data instead of rendering an invented health shape.
- Incidents are now **first-class durable rows** (`incidents`) and acknowledgements /
  recovery requests are append-only `recovery_actions` (migration `0022`). A resolved
  incident survives pruning of the alert that raised it. A resume action records a
  request only (`changes_trading_state=false`); it cannot release the kill switch or
  authorise live trading. Pre-migration databases degrade to the derived read-only view
  and return HTTP 503 for writes.
- `GET /api/operations/incidents/{id}?page=&limit=` returns one persisted incident and
  its complete recovery-action history, newest first, scoped to that incident, with
  `total/pages/has_next/has_previous`. Unknown ids are 404; actions from other incidents
  and incident-less resume requests never appear in the history.

Calendar requests from the operator were folded in:

- System Health shows the provider status and the high-impact events SCOUT sees.
- Every health check prefetches the calendar window; an unavailable feed records one
  durable `market_data_failure` alert per 6-hour window and appears as an incident.
- **Live FMP validation is blocked**: this environment has no API key and no network,
  so the vendor response could not be exercised. This is recorded as a limitation, not
  as a pass.

### Files

New: `app/operations/{__init__,service}.py`, `app/api/routes_operations.py`,
`app/api/routes_operations_ws.py`,
`frontend/src/pages/{IntelligenceDesk,TradingPipeline,SystemHealth,FailureRecovery}.jsx`,
`frontend/src/lib/live.js`, `frontend/scripts/live.test.mjs`,
`tests/test_operations_api.py`, `tests/test_live_socket_client.py`,
`tests/test_operations_ws.py`, `tests/test_operations_console.py`,
`tests/test_agent_runs_durable.py`, `tests/test_audit_chain_durable.py`,
`migrations/versions/{0022_incidents_recovery_actions,0023_agent_runs,0024_durable_audit_chain}.py`.

Modified: `app/main.py`, `app/db/models.py` (`IncidentRecord`, `RecoveryActionRecord`),
`app/intelligence/review.py` (process-wide run store), `frontend/src/App.jsx`,
`frontend/src/lib/api.js`, `frontend/src/lib/hooks.js`, `frontend/src/components/ui.jsx`,
`frontend/src/pages/{IntelligenceDesk,TradingPipeline,SystemHealth,FailureRecovery}.jsx`,
`frontend/vite.config.js`, `tests/conftest.py`, `tests/test_console_shell.py`,
`tests/test_console_smoke.py`, `tests/test_migrations.py`.

### Verification

| Check | Result |
|---|---|
| Operations tests | 29 passed (API 17 + socket 8 + console 4) |
| Live client tests | 4 passed in Node (simulated WebSocket, no browser/network) |
| Migration chain | `alembic upgrade head` creates `incidents` + `recovery_actions`; asserted |
| Agent-run durability | 6 passed: write-through, restart history, no double count, corrupt row skipped, missing table tolerated |
| Audit-chain durability | 8 passed: links, restart, continuation, tamper/delete detection, stream isolation, missing table; plus migration reversibility |
| Full suite | **1,935 collected, 0 failed, exit 0** |
| Live channel smoke | Four routes render with concurrent sockets; zero unhandled server errors |
| `npm run build` | clean |
| Headless Chrome | all four new routes mount, plus existing routes and settings tabs |

## Outstanding work

| Item | Priority | Notes |
|---|---|---|
| Apply migrations `0022`–`0024` | High | Created and tested on an isolated SQLite database; **not run against the deployment** — operator runs `alembic upgrade head` |
| Live economic-calendar verification | Medium | A real FMP key and network call are needed to confirm the vendor response in production |
| M9 — Intelligence Desk frontend | Medium | Agents run but their records are not yet exposed through an API/page |
| M8 — MT5/cTrader demo verification | Medium | Mocked tests exist; no live session was verified |
| M10 — end-to-end paper validation | Medium | Basic e2e tests exist; a full multi-engine soak is outstanding |
| M11 — independent security review | Medium | Existing review document predates the agent integration |
| `AGENTS_ENABLED` on the deployment | — | Deliberately left **false**; enabling it is an operator decision after demo validation |

## Known limitations

1. The audit chain is durable (`audit_chain`, migration `0024`) and is re-verified at startup and across restarts.
2. Agent run records are durable (`agent_runs`, migration `0023`), as are incidents and recovery actions.
3. The real FMP calendar is implemented and mock-verified; it has not been called against the live vendor in this environment (no key/network).
4. `AgentContext.proposal.confidence` is 0.5 because the strategy does not publish a confidence; it is recorded, not invented as a high value.
5. CI config is unverified offline (ruff/mypy could not be installed).

## Next recommended milestone

**M9 — Intelligence Desk**, with a narrowly scoped process-wide agent-run store and a
read-only endpoint/page, so the now-wired agents are visible to the operator. Do not
enable `AGENTS_ENABLED` on the deployment until a demo validation run has been observed.
