# Implementation Roadmap — MtaaGrid Auto

**Date:** 2026-12-07
**Status:** Milestones M0–M7 delivered (M2 durable half open; M6 now integrated with the supervised cycle). M8–M11 outstanding.

---

## Milestones

### M0 — Safety baseline ✅ DELIVERED

**Objective:** Enforce paper-only operating mode; correct live-authorisation discrepancy; make execution path enforce trading mode.

**Deliverables:**
- `ExecutionAuthorisation` gains `trading_mode`; `permits(LIVE)`/`require(LIVE)` require the label
- Boot validation refuses contradictory label (`app/safety.py`)
- Frontend derives live verdict from server posture
- Startup logs report actual permissions

**Dependencies:** None
**Complexity:** Medium
**Tests:** `tests/test_trading_mode_gate.py` (9), `tests/test_console_live_copy.py`
**Status:** Complete

---

### M1 — Execution governance ✅ DELIVERED

**Objective:** Introduce verifiable execution-authorisation mechanism (Ed25519-signed, 30s, single-use, bound to account/broker/environment/instrument/direction/volume/SL/TP/spread/client-order-id).

**Deliverables:**
- `app/execution/authorisation_token.py` — `ExecutionAuthorisationToken`, `ExecutionAuthorisationAuthority`, `verify_authorisation`
- 12 verification checks (signature, expiry, single-use, account, broker, environment, instrument, direction, volume, stop/target, kill switch, permission/audit)
- 19 refusal codes
- Wired into both `ExecutionEngine` and `AccountExecutionEngine`

**Dependencies:** M0
**Complexity:** High
**Tests:** `tests/test_execution_authorisation.py` (37)
**Status:** Complete (issuance by supervisor in M7)

---

### M2 — LOGGER hardening ✅ DELIVERED (durable)

**Objective:** Tamper-evident audit trail; audit failure blocks new entries; protective closes allowed.

**Deliverables:**
- `app/observability/chain.py` — hash-linked records, chain verification, published head
- Failed lifecycle log refuses new entries (`AUDIT_UNAVAILABLE`)
- Protective close still works via separately controlled safety path
- Durable `audit_chain` table (migration 0024) with startup re-verification

**Dependencies:** M0, M1
**Complexity:** Medium
**Tests:** `tests/test_audit_chain.py` (14) + `tests/test_audit_chain_durable.py` (8)
**Status:** Complete; durable, tamper-evident and verified across restarts

---

### M3 — PORTFOLIO GUARD ✅ DELIVERED

**Objective:** Deterministic portfolio-wide risk governance.

**Deliverables:**
- `app/risk/portfolio.py` — `compute_portfolio()`, `project_portfolio_order()`
- Aggregates per-account exposure from all books
- May reduce, never increase
- Unmeasured refuses (`PORTFOLIO_UNMEASURED`)
- Wired into `AccountExecutionEngine.execute` (opt-in via `self.portfolio`)

**Dependencies:** M1
**Complexity:** High
**Tests:** `tests/test_portfolio_guard.py` (11)
**Status:** Complete

---

### M4 — Agent contracts and infrastructure ✅ DELIVERED

**Objective:** Strict agent input/output contracts; `agent_runs` records; AI optional.

**Deliverables:**
- `app/agents/contracts.py` — `Proposal`, `Challenge`, `Veto`, `AgentRun`, `AgentContext`, `EvidenceRef`
- `app/agents/base.py` — `run_agent()` runner, `InMemoryAgentRunStore`, `Agent` protocol
- Unknown fields refused; semantics validated; evidence required; AI optional and labelled
- `app/agents/scout.py`, `app/agents/analyst.py`, `app/agents/skeptic.py` — agent implementations
- Boundary test: no agent module imports broker/execution/risk

**Dependencies:** M1
**Complexity:** Medium
**Tests:** `tests/test_agent_contracts.py` (33)
**Status:** Contracts, runner, `Discovery`/`Proposal`/`Challenge` validation and boundary tests complete; the agents run as supervised stages (M6).

---

### M5 — DATA GUARD ✅ DELIVERED

**Objective:** Central deterministic market-data validation layer.

**Deliverables:**
- `app/market_data/guard.py` — `DataGuard` returning PASS/BLOCKED/ERROR/TIMEOUT
- Checks: symbol, timeframe, frame, timestamps, duplicates, OHLC, gaps, staleness, session, feed, quote, spread
- Wired into `EngineWorker._evaluate` before strategy runs
- Staleness opt-in (`DATA_GUARD_STALENESS`, default false)

**Dependencies:** M4
**Complexity:** Medium
**Tests:** `tests/test_data_guard.py` (32)
**Status:** Complete

---

### M6 — SCOUT, ANALYST, SKEPTIC ✅ DELIVERED

**Objective:** Intelligence agents as independent proposal and review components.

**Deliverables:**
- SCOUT — discovers potential opportunities; cannot approve or execute
- ANALYST — evaluates opportunities using market data, strategy rules, evidence; cannot approve own recommendation or execute
- SKEPTIC — independently challenges; can issue veto that blocks; no agent may override veto
- `app/agents/scout.py`, `app/agents/analyst.py`, `app/agents/skeptic.py`
- Deterministic validation around all AI outputs

**Dependencies:** M4, M5
**Complexity:** High
**Tests:** `tests/test_agent_contracts.py` (33)
**Status:** Evidence-driven agents; SKEPTIC veto blocks before risk; errors and timeouts fail closed; wired through `app/intelligence/review.py` and `EngineWorker`. Event awareness uses a real FMP calendar (P1-5), with explicit unavailability rather than synthetic substitution.

**Outstanding work:**
- SCOUT needs real market-data inspection (volatility, volume anomalies, session detection)
- ANALYST needs strategy application and indicator evaluation
- SKEPTIC needs contradiction detection, reward/risk evaluation, exposure checks
- Full wiring into supervised cycle (M7)
- Economic-events source (P1-5) for SCOUT event awareness

---

### M7 — SUPERVISOR ✅ DELIVERED

**Objective:** Deterministic orchestration of complete trading cycle.

**Deliverables:**
- `app/execution/supervisor.py` — `CycleSupervisor` with fixed stage order: data → proposal → risk → portfolio → authorisation → execution
- Single-flight per account (concurrent cycle returns `CYCLE_IN_PROGRESS`)
- Timeouts per stage (`CYCLE_STAGE_TIMEOUT_SECONDS`, default 5)
- Only issuer of authorisations (holds `ExecutionAuthorisationAuthority`)
- Wired into `EngineWorker` via `cycle_supervisor` parameter (opt-in via `SUPERVISED_CYCLES_ENABLED`)
- `app/config.py` — `SUPERVISED_CYCLES_ENABLED` (default false), `CYCLE_STAGE_TIMEOUT_SECONDS`

**Dependencies:** M1–M6
**Complexity:** High
**Tests:** `tests/test_trading_supervisor.py` (14), `tests/test_supervised_worker.py` (6)
**Status:** Complete; wired into live path

---

### M8 — MT5 and cTrader verification 📋 PLANNED

**Objective:** Validate each broker independently; separate connections, sessions, engines, demo/live permissions, environment config, health status, reconciliation.

**Deliverables:**
- Mocked tests for MT5 and cTrader broker paths
- Controlled demo verification (no real-money orders)
- Separate health status per broker
- Reconciliation processes per broker
- Automated architectural tests preventing forbidden imports

**Dependencies:** M7
**Complexity:** Medium
**Tests:** TBD
**Status:** Planned

---

### M9 — Intelligence Desk & Operations pages ✅ DELIVERED

**Objective:** Integrate agent architecture into existing frontend.

**Deliverables:**
- Agent status display
- Current trading cycle visibility
- Market-data quality indicator
- Scout discoveries, Analyst conclusions, Skeptic challenges
- Risk decisions, portfolio decisions, Supervisor decisions
- Execution authorisations, broker execution, reconciliation, audit history

**Dependencies:** M6, M7
**Complexity:** Medium
**Tests:** `tests/test_operations_api.py` (10), `tests/test_operations_console.py` (4), Chrome smoke covering all four routes
**Status:** Delivered as four integrated pages: Intelligence Desk, Trading Pipeline, System Health, Failure & Recovery, served by a read-only authenticated WebSocket (`/ws/operations`) with REST polling as fallback. Agent runs are durable in `agent_runs` (migration 0023) and merged with live process memory. Incidents and recovery actions are durable (migration 0022: `incidents`, `recovery_actions`); recovery is limited to acknowledgement and a recorded resume request.

---

### M10 — End-to-end paper validation 📋 PLANNED

**Objective:** Complete simulated trading cycles; verify entire pipeline from market data to simulated execution.

**Deliverables:**
- Normal and adverse condition testing
- All invariants verified (execution safety, reliability, isolation, auditability)
- No real broker orders submitted

**Dependencies:** M7, M8, M9
**Complexity:** High
**Tests:** TBD
**Status:** Planned

---

### M11 — Independent security and execution review 📋 PLANNED

**Objective:** Fresh audit of completed implementation.

**Deliverables:**
- New audit report
- Verification of all invariants
- Documentation of remaining risks

**Dependencies:** M10
**Complexity:** Medium
**Tests:** TBD
**Status:** Planned

---

## Open items (not yet addressed)

| Item | Priority | Notes |
|---|---|---|
| SEC-1: Scoped settings silent fallback | High | Needs fail-loud policy decision |
| SEC-2: Process-local rate limiting | Medium | Single-worker enforcement or Redis |
| P1-5: Economic-events data source | High | Needed for SCOUT event awareness |
| P1-2 durable half: hash chain persistence | High | Needs approved migration |
| M9 — Intelligence Desk | Medium | Agent runs exist but are not exposed in the console |
| P1-2 durable chain | High | Needs an approved additive migration |
| M8, M10, M11 | Medium | Broker demo verification, e2e soak, independent review |

---

## Dependency graph

```
M0 (safety) → M1 (authorisation) → M2 (audit) → M3 (portfolio)
                      ↓
              M4 (contracts) → M5 (data guard) → M6 (agents) → M7 (supervisor) → M8 (broker verification)
                                                                      ↓
                                                              M9 (frontend) → M10 (e2e) → M11 (review)
```