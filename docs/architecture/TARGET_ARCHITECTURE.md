# Target Architecture — MtaaGrid Auto

**Date:** 2026-12-07

---

## Overview

MtaaGrid Auto evolves from a single-process trading application into a governed
hybrid trading platform with independent intelligence components, deterministic
risk governance, and verifiable execution authorisation.

---

## Architectural layers

```
┌─────────────────────────────────────────────────────────────────────┐
│  Frontend (React + Vite)                                           │
│  ├── Intelligence Desk (agent status, cycle, decisions)             │
│  ├── Configuration Centre (runtime settings, accounts, engines)     │
│  └── Safety indicators derived from backend posture                 │
├─────────────────────────────────────────────────────────────────────┤
│  API Layer (FastAPI)                                               │
│  ├── SafetyMiddleware (blocks execution paths, mode headers)        │
│  ├── Authentication (API key + bearer token + role gate)            │
│  ├── Rate limiting (fixed window)                                   │
│  └── 21 routers, 163 handlers                                      │
├─────────────────────────────────────────────────────────────────────┤
│  Shared Market Intelligence                                         │
│  ├── Market data providers (synthetic, cTrader)                     │
│  ├── Indicators (9 families)                                       │
│  ├── Quality validation (candles, ticks, spreads)                  │
│  └── DATA GUARD (PASS/BLOCKED/ERROR/TIMEOUT)                       │
├─────────────────────────────────────────────────────────────────────┤
│  Intelligence Agents (independent, no broker/execution/risk imports)│
│  ├── SCOUT — discovers opportunities                               │
│  ├── ANALYST — evaluates and proposes                              │
│  └── SKEPTIC — challenges and vetoes                               │
├─────────────────────────────────────────────────────────────────────┤
│  Deterministic Risk Governance                                      │
│  ├── RISK — per-trade risk gate (~30 checks, pure Python)           │
│  ├── PORTFOLIO GUARD — aggregate exposure across accounts/engines   │
│  ├── Sizing — position size from risk budget                        │
│  └── Exposure — per-account and aggregate notional caps             │
├─────────────────────────────────────────────────────────────────────┤
│  Trading Orchestration                                              │
│  ├── SUPERVISOR — deterministic cycle orchestration                  │
│  │   data → proposal → risk → portfolio → authorisation → execution│
│  ├── Cycle ID — unique per cycle                                    │
│  ├── Timeouts — per-stage deadlines                                 │
│  └── Single-flight — one cycle per account at a time                │
├─────────────────────────────────────────────────────────────────────┤
│  Execution Authorisation                                            │
│  ├── ExecutionAuthorisationAuthority — sole issuer (SUPERVISOR)      │
│  ├── Ed25519-signed tokens — 30s TTL, single-use                   │
│  ├── Binds: authz_id, cycle_id, account_id, broker, environment,    │
│  │   instrument, direction, volume, SL, TP, spread, client_order_id,│
│  │   issued_by, issued_at, expires_at, evidence, signature          │
│  └── Executor independently verifies 12 checks                      │
├─────────────────────────────────────────────────────────────────────┤
│  Broker Execution                                                   │
│  ├── ExecutionEngine — routes to adapter, idempotency, reconciliation│
│  ├── AccountExecutionEngine — per-account path                      │
│  ├── MT5 adapter (simulated / bridge / native)                     │
│  └── cTrader adapter (read-only / orders-scope)                    │
├─────────────────────────────────────────────────────────────────────┤
│  Audit and Reconciliation                                           │
│  ├── Execution events — stage-by-stage lifecycle                    │
│  ├── Hash-linked audit chain — tamper-evident                       │
│  ├── Agent run records — identity, cycle, inputs, output, status    │
│  └── Settings audit — configuration change trail                   │
├─────────────────────────────────────────────────────────────────────┤
│  Persistence (PostgreSQL / SQLite)                                  │
│  ├── 27 tables: accounts, engines, execution ledger, risk state,     │
│  │   control, configuration, auth, observability                    │
│  └── Alembic migrations (21, head 0021)                             │
└─────────────────────────────────────────────────────────────────────┘
```

---

## Component permissions

| Component | Permission |
|---|---|
| SCOUT | Discover opportunities |
| ANALYST | Analyse and propose |
| SKEPTIC | Challenge and veto |
| DATA GUARD | Validate market data |
| RISK | Approve or reject risk parameters |
| PORTFOLIO GUARD | Approve or reject aggregate exposure |
| SUPERVISOR | Orchestrate and issue execution authorisation |
| EXECUTOR | Execute only valid authorisations |
| LOGGER | Persist and verify audit records |

---

## Architectural boundaries

### Least privilege

- AI agents never import broker adapters, execution services, or risk modules
- AI agents never directly call order-submission methods
- RISK, PORTFOLIO GUARD, SUPERVISOR remain deterministic
- EXECUTOR independently verifies authorisation
- LOGGER does not depend on AI
- No component bypasses the emergency stop

### Automated boundary tests

- `tests/test_agent_contracts.py` — forbids `app.broker`, `app.execution`, `app.risk` imports in `app/agents/`
- `tests/test_console_live_copy.py` — frontend safety claims derived from server

---

## Broker isolation

- MT5 and cTrader have separate:
  - Broker connections
  - Account sessions
  - Execution engines
  - Demo/live permissions
  - Environment configuration
  - Health status
  - Reconciliation processes
- Demo and live environments never mixed
- Account credentials encrypted at rest (Fernet)

---

## Data flow (supervised cycle)

```
MARKET DATA
  → DATA GUARD (validate)
  → SCOUT (discover opportunities)
  → ANALYST (evaluate and propose)
  → SKEPTIC (challenge, veto if needed)
  → RISK (approve/reject risk parameters)
  → PORTFOLIO GUARD (approve/reject aggregate exposure)
  → SUPERVISOR (orchestrate, issue authorisation)
  → EXECUTOR (verify authorisation, submit)
  → BROKER (execute)
  → RECONCILIATION (verify fill)
  → LOGGER (persist and verify audit records)
```

---

## Safety invariants

1. Paper mode cannot execute against a live account
2. A live account cannot be reached by a paper engine
3. Missing execution authorisation blocks submission
4. Invalid signature blocks submission
5. Expired authorisation blocks submission
6. Reused authorisation blocks second submission
7. Mismatched account/broker/environment/volume/instrument blocks submission
8. Emergency stop blocks new entries
9. Missing risk decision blocks submission
10. SKEPTIC veto blocks submission
11. Portfolio Guard rejection blocks submission
12. Audit failure blocks new entries
13. No component bypasses the emergency stop