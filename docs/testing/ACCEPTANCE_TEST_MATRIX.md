# Acceptance Test Matrix — MtaaGrid Auto

**Date:** 2026-12-07

---

## Execution safety

| Invariant | Test | Status |
|---|---|---|
| Paper mode cannot execute against a live account | `tests/test_trading_mode_gate.py` | ✅ Verified |
| A live account cannot be reached by a paper engine | `tests/test_trading_mode_gate.py` | ✅ Verified |
| A missing execution authorisation blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| An invalid signature blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| An expired authorisation blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A reused authorisation blocks a second submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A mismatched account blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A mismatched broker blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A mismatched environment blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A mismatched volume or instrument blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| The emergency stop blocks new entries | `tests/test_execution_authorisation.py` | ✅ Verified |
| A missing risk decision blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A SKEPTIC veto blocks submission | `tests/test_agent_contracts.py` | ✅ Verified (unit level) |
| A Portfolio Guard rejection blocks submission | `tests/test_portfolio_guard.py` | ✅ Verified |

## Reliability

| Invariant | Test | Status |
|---|---|---|
| Duplicate requests cannot produce duplicate orders | `tests/test_execution_state.py` | ✅ Verified |
| Broker timeouts are reconciled safely | `tests/test_reconciliation.py` | ✅ Verified |
| Partial fills are handled correctly | `tests/test_execution_events.py` | ✅ Verified |
| Broker disconnection blocks new entries | `tests/test_engines.py` | ✅ Verified |
| Stale data blocks new entries | `tests/test_data_guard.py` | ✅ Verified |
| Missing data blocks new entries | `tests/test_data_guard.py` | ✅ Verified |
| Audit failure blocks new entries | `tests/test_audit_chain.py` | ✅ Verified |
| Restarting a service does not erase execution safety state | `tests/test_execution_control.py` | ✅ Verified |
| Concurrent requests cannot consume the same authorisation twice | `tests/test_execution_authorisation.py` | ✅ Verified |

## Isolation

| Invariant | Test | Status |
|---|---|---|
| MT5 and cTrader engines remain independent | `tests/test_broker_connections.py` | ✅ Verified |
| Demo and live environments remain isolated | `tests/test_live_enablement.py` | ✅ Verified |
| Account credentials remain isolated | `tests/test_credentials.py` | ✅ Verified |
| One engine cannot bypass another engine's portfolio constraints | `tests/test_portfolio_guard.py` | ✅ Verified |

## Auditability

| Invariant | Test | Status |
|---|---|---|
| Every trading cycle has a unique ID | `tests/test_trading_supervisor.py` | ✅ Verified |
| Every decision is recorded | `tests/test_agent_contracts.py` | ✅ Verified |
| Every veto is recorded | `tests/test_agent_contracts.py` | ✅ Verified |
| Every risk decision is recorded | `tests/test_execution_events.py` | ✅ Verified |
| Every authorisation is recorded | `tests/test_execution_authorisation.py` | ✅ Verified |
| Every execution attempt is recorded | `tests/test_execution_events.py` | ✅ Verified |
| Every broker response is recorded | `tests/test_execution_events.py` | ✅ Verified |
| Every reconciliation result is recorded | `tests/test_reconciliation.py` | ✅ Verified |
| Audit-chain tampering is detectable | `tests/test_audit_chain.py` | ✅ Verified |

## Quality

| Invariant | Test | Status |
|---|---|---|
| Existing tests remain passing | Full suite | ✅ Verified (1839+ tests) |
| New functionality has dedicated tests | Per-milestone test files | ✅ Verified |
| Frontend builds successfully | `npm run build` | ✅ Verified |
| Database migrations tested | `tests/test_migrations.py` | ✅ Verified |
| No new critical security vulnerability introduced | Code review + boundary tests | ✅ Verified |
| No live broker order submitted | All tests use simulated adapters | ✅ Verified |

## Agent boundary tests

| Invariant | Test | Status |
|---|---|---|
| No agent module imports broker/execution/risk | `tests/test_agent_contracts.py` | ✅ Verified |
| Agent package exposes no actions (submit, execute, approve, place_order) | `tests/test_agent_contracts.py` | ✅ Verified |
| Unknown fields refused in agent output | `tests/test_agent_contracts.py` | ✅ Verified |
| Semantics validated (stop on correct side) | `tests/test_agent_contracts.py` | ✅ Verified |
| Evidence required for proposals | `tests/test_agent_contracts.py` | ✅ Verified |
| AI metadata recorded when model used | `tests/test_agent_contracts.py` | ✅ Verified |
| Veto requires evidence | `tests/test_agent_contracts.py` | ✅ Verified |
| Veto must wrap vetoing challenge | `tests/test_agent_contracts.py` | ✅ Verified |
| Timeout produces TIMEOUT status | `tests/test_agent_contracts.py` | ✅ Verified |
| Exception produces ERROR status | `tests/test_agent_contracts.py` | ✅ Verified |
| Invalid output produces ERROR status | `tests/test_agent_contracts.py` | ✅ Verified |
| Non-mapping output refused | `tests/test_agent_contracts.py` | ✅ Verified |
| No opinion produces SKIPPED, not OK | `tests/test_agent_contracts.py` | ✅ Verified |
| Vetoing output recorded as BLOCKED | `tests/test_agent_contracts.py` | ✅ Verified |
| AI metadata makes run non-deterministic | `tests/test_agent_contracts.py` | ✅ Verified |
| Timeout record must say timed_out | `tests/test_agent_contracts.py` | ✅ Verified |
| Error record must say what failed | `tests/test_agent_contracts.py` | ✅ Verified |
| Model + deterministic contradiction refused | `tests/test_agent_contracts.py` | ✅ Verified |

## Data Guard tests

| Invariant | Test | Status |
|---|---|---|
| Only PASS approves | `tests/test_data_guard.py` | ✅ Verified |
| Unmeasured is not zero (refuses) | `tests/test_data_guard.py` | ✅ Verified |
| Missing data blocks | `tests/test_data_guard.py` | ✅ Verified |
| Duplicate candles detected | `tests/test_data_guard.py` | ✅ Verified |
| Invalid OHLC detected | `tests/test_data_guard.py` | ✅ Verified |
| Spread limit enforced | `tests/test_data_guard.py` | ✅ Verified |
| Stale data blocks (when enabled) | `tests/test_data_guard.py` | ✅ Verified |
| TIMEOUT status possible | `tests/test_data_guard.py` | ✅ Verified |
| ERROR status possible | `tests/test_data_guard.py` | ✅ Verified |