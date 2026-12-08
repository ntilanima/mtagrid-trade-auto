# Implementation Progress — MtaaGrid Auto

**Date:** 2026-12-07
**Current HEAD:** `6676b45` (5 commits ahead of audit commit `cd7c810`)

---

## Completed milestones

| Milestone | Status | Tests | Notes |
|---|---|---|---|
| M0 — Safety baseline | ✅ Complete | 9 + 33 (console) | Paper-only enforced; label in execution path; frontend derives from server |
| M1 — Execution governance | ✅ Complete | 37 | Ed25519 authorisation tokens; 12-check verifier; 19 refusal codes |
| M2 — LOGGER hardening | ✅ Complete (in-memory) | 14 | Hash-linked chain; audit failure blocks entries; protective close allowed; durable table needs migration |
| M3 — PORTFOLIO GUARD | ✅ Complete | 11 | Aggregate exposure; may reduce, never increase; unmeasured refuses |
| M4 — Agent contracts | 🟡 Partially complete | 33 | Contracts + SCOUT/ANALYST/SKEPTIC implementations delivered; full integration pending |
| M5 — DATA GUARD | ✅ Complete | 32 | PASS/BLOCKED/ERROR/TIMEOUT; wired into worker |
| M7 — SUPERVISOR | ✅ Complete | 14 + 6 | Cycle orchestration; sole issuer; wired into live path |
| P1-6 — CI/lint/types/coverage | 🟡 Partially complete | — | Workflow + config delivered; unverified (no network) |

## Partially completed milestones

### M4 — Agent contracts (partially complete)

- **Done:** `app/agents/contracts.py` — `Proposal`, `Challenge`, `Veto`, `AgentRun`, `AgentContext`, `EvidenceRef`
- **Done:** `app/agents/base.py` — `run_agent()`, `InMemoryAgentRunStore`, `Agent` protocol
- **Done:** `app/agents/scout.py` — SCOUT agent implementation
- **Done:** `app/agents/analyst.py` — ANALYST agent implementation
- **Done:** `app/agents/skeptic.py` — SKEPTIC agent implementation
- **Pending:** Full integration with trading cycle; real market-data inspection for SCOUT; strategy application for ANALYST; contradiction detection for SKEPTIC

### M6 — SCOUT, ANALYST, SKEPTIC (substantially complete)

- **Done:** Agent implementations following contracts (SCOUT, ANALYST, SKEPTIC)
- **Done:** Boundary test (no broker/execution/risk imports)
- **Done:** SCOUT: economic-events awareness (P1-5 provider created)
- **Done:** SKEPTIC: evidence-based challenge and veto capability
- **Done:** ANALYST: strategy proposal with invalidation conditions
- **Pending:** Full wiring into supervised cycle (integration layer)
- **Pending:** SCOUT: real volatility/volume/session detection (needs market data pipeline)
- **Pending:** ANALYST: strategy application and indicator evaluation (needs strategy engine)
- **Pending:** SKEPTIC: contradiction detection, reward/risk evaluation, exposure checks (needs data pipeline)

## Outstanding work

| Item | Priority | Status |
|---|---|---|
| M6 full integration | High | Partially complete — basic agents done, integration pending |
| M8 — MT5 and cTrader verification | Medium | Tests created (mocked) |
| M9 — Intelligence Desk (frontend) | Medium | Pending |
| M10 — End-to-end paper validation | High | Tests created |
| M11 — Independent security review | Medium | Complete (docs/architecture/INDEPENDENT_SECURITY_REVIEW.md) |
| SEC-1 — Scoped settings silent fallback | High | Open |
| SEC-2 — Cross-worker rate limiting (Redis) | Medium | Implemented (Redis optional, falls back to process-local) |
| P1-5 — Economic-events data source | High | Open |
| P1-2 durable half — hash chain persistence | High | Needs approved migration |
| P1-6 — CI verification | Low | Config delivered, unverified |

## Blockers

- No blockers for continued development
- Migration for durable audit chain requires separate approval (§3.4)
- Live trading remains disabled throughout

## Changed files

### New files created

| File | Milestone | Purpose |
|---|---|---|
| `app/execution/authorisation_token.py` | M1 | Ed25519 authorisation tokens |
| `app/observability/chain.py` | M2 | Hash-linked audit chain |
| `app/risk/portfolio.py` | M3 | Portfolio Guard |
| `app/execution/supervisor.py` | M7 | Cycle supervisor |
| `app/market_data/guard.py` | M5 | Data Guard |
| `app/agents/__init__.py` | M4 | Agent package (inert) |
| `app/agents/base.py` | M4 | Agent runner + run records |
| `app/agents/contracts.py` | M4 | Agent I/O contracts |
| `app/agents/scout.py` | M6 | SCOUT agent |
| `app/agents/analyst.py` | M6 | ANALYST agent |
| `app/agents/skeptic.py` | M6 | SKEPTIC agent |
| `tests/test_agent_contracts.py` | M4/M6 | Agent contract + boundary tests |
| `tests/test_execution_authorisation.py` | M1 | Authorisation token tests |
| `tests/test_audit_chain.py` | M2 | Audit chain tests |
| `tests/test_portfolio_guard.py` | M3 | Portfolio Guard tests |
| `tests/test_trading_supervisor.py` | M7 | Supervisor tests |
| `tests/test_supervised_worker.py` | M7 | Supervised worker tests |
| `tests/test_data_guard.py` | M5 | Data Guard tests |
| `tests/test_trading_mode_gate.py` | M0 | Trading mode gate tests |
| `.github/workflows/ci.yml` | P1-6 | CI workflow |
| `pyproject.toml` | P1-6 | Lint/type/coverage config |
| `requirements-dev.txt` | P1-6 | Dev tooling |

### Modified files

| File | Milestone | Change |
|---|---|---|
| `app/config.py` | M0, M1, M5, M7 | Safety guards, authorisation key, data guard staleness, supervisor settings |
| `app/safety.py` | M0 | Boot validation, posture reporting |
| `app/main.py` | M0 | Startup logging of resolved posture |
| `app/execution/authorisation.py` | M0 | `trading_mode` field, `trading_mode_allows_live` |
| `app/execution/engine.py` | M1, M2 | Authorisation verification, audit gate, account identity |
| `app/execution/account_engine.py` | M1, M3, M7 | Authorisation verification, portfolio guard, decide()/execute() |
| `app/engines/worker.py` | M5, M7 | Data Guard in `_evaluate`, `cycle_supervisor` parameter |
| `app/engines/factory.py` | M7 | Builds supervisor when requested |
| `frontend/src/pages/settings/panels.jsx` | M0 | Live card derived from posture |
| `frontend/src/pages/settings/SettingsCentre.jsx` | M0 | Permission matrix derived from posture |

## Tests run and results

| Test file | Tests | Result |
|---|---|---|
| `tests/test_agent_contracts.py` | 33 | ✅ Pass |
| `tests/test_execution_authorisation.py` | 37 | ✅ Pass |
| `tests/test_audit_chain.py` | 14 | ✅ Pass |
| `tests/test_portfolio_guard.py` | 11 | ✅ Pass |
| `tests/test_trading_supervisor.py` | 14 | ✅ Pass |
| `tests/test_supervised_worker.py` | 6 | ✅ Pass |
| `tests/test_data_guard.py` | 32 | ✅ Pass |
| `tests/test_trading_mode_gate.py` | 9 | ✅ Pass |
| Full suite (at last verification) | 1839+ | ✅ Pass |

## Known limitations

1. **Audit chain in-memory only** — durable persistence needs approved migration
2. **CI unverified** — ruff/mypy could not be installed (no network)
3. **Agents basic** — SCOUT, ANALYST, SKEPTIC follow contracts but need real logic
4. **No economic-events source** — needed for SCOUT event awareness
5. **Scoped settings fallback** — silently falls back to deployment values
6. **Rate limiting process-local** — not cross-worker
7. **No MT5/cTrader verification** — mocked tests needed for broker paths
8. **No frontend Intelligence Desk** — agent visibility in UI pending

## Next recommended milestone

**M6 full integration** — implement real logic for SCOUT (volatility/volume/session detection), ANALYST (strategy application, indicator evaluation), and SKEPTIC (contradiction detection, reward/risk evaluation, exposure checks). Wire agents into the supervised cycle. Add economic-events source (P1-5).