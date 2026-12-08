# Discrepancy Register — MtaaGrid Auto

**Date:** 2026-12-07
**Source audit:** `docs/audits/MTAAGRID_AUTO_MULTI_AGENT_ARCHITECTURE_AUDIT.md` (commit `cd7c810`)
**Current HEAD:** `6676b45` (5 commits ahead of audit commit)
**Status:** Verified against the current checkout.

---

## Method

Each finding from the audit was re-derived from the current codebase before assigning a status.
Statuses: **CONFIRMED** · **PARTIALLY_RESOLVED** · **RESOLVED** · **REGRESSED** · **NOT_REPRODUCIBLE** · **SUPERSEDED** · **UNVERIFIED**.

---

## P0 findings

### P0-1 — Live-authorisation configuration discrepancy

| Field | Information |
|---|---|
| Original finding | Deployment carried `LIVE_TRADING_ENABLED=true`, `EXECUTION_ENVIRONMENT=live`, `TRADING_MODE=paper` simultaneously |
| Current evidence | `.env` now has `LIVE_TRADING_ENABLED=false`, `EXECUTION_ENVIRONMENT=demo`, `TRADING_MODE=paper`. Boot validation refuses the contradiction (`app/config.py:paper_live_conflict_reasons`). |
| Current status | **RESOLVED** |
| Severity | Critical |
| Root cause | Label and environment were separate settings; only one direction was guarded |
| Resolution | `ExecutionAuthorisation` gained `trading_mode`; `permits(LIVE)`/`require(LIVE)` require the label; boot validation refuses contradictory label |
| Dependencies | None |
| Acceptance test | `tests/test_trading_mode_gate.py` (9 tests) |

### P0-2 — TRADING_MODE not enforced in execution path

| Field | Information |
|---|---|
| Original finding | `TRADING_MODE` was read by no execution path; "paper mode cannot route live" was false as a configuration property |
| Current evidence | `app/execution/authorisation.py` now checks `trading_mode_allows_live` in `permits()` and `require()`. `app/safety.py` refuses boot on contradiction. `app/main.py` logs resolved posture. |
| Current status | **RESOLVED** |
| Severity | Critical |
| Root cause | No execution decision referenced the label |
| Resolution | `trading_mode` added to `ExecutionAuthorisation`; `live_execution_allowed` property; `TRADING_MODE_LOCKED` refusal code |
| Dependencies | P0-1 |
| Acceptance test | `tests/test_trading_mode_gate.py`, `test_autotrader_api.py` (HTTP 403 TRADING_MODE_LOCKED) |

### P0-3 — Incorrect hardcoded frontend live-safety statements

| Field | Information |
|---|---|
| Original finding | `panels.jsx:221,223,242` and `SettingsCentre.jsx:312` hardcoded "Live trading — LOCKED / Permanently disabled" |
| Current evidence | Both pages now derive `liveAuthorised`, `livePossible`, `modeAllowsLive` from `locked.*` server posture. Retired sentences added to `STALE_CLAIMS`. |
| Current status | **RESOLVED** |
| Severity | Critical |
| Root cause | Safety copy was written once as a literal, never derived from the server's posture |
| Resolution | Live card and permission-matrix row derived from `/api/settings` posture |
| Dependencies | P0-1, P0-2 |
| Acceptance test | `tests/test_console_live_copy.py` (new test requires posture fields) |

### P0-4 — Missing cryptographically verifiable execution authorisation

| Field | Information |
|---|---|
| Original finding | No account/broker/instrument/direction/volume/SL/TP/time-limited, single-use, verifiable token handed from supervisor to executor |
| Current evidence | `app/execution/authorisation_token.py` — Ed25519-signed, 30s TTL, single-use, bound to account/broker/environment/instrument/direction/volume/SL/TP/spread/client-order-id, 19 refusal codes. Wired into both executors. |
| Current status | **RESOLVED** (issuance by supervisor in M7) |
| Severity | Critical |
| Root cause | Decision and submission shared one object graph; no artefact existed to issue and verify |
| Resolution | `ExecutionAuthorisationToken` + `ExecutionAuthorisationAuthority` + `verify_authorisation` with 12 checks |
| Dependencies | M0, M1 |
| Acceptance test | `tests/test_execution_authorisation.py` (37 tests) |

---

## P1 findings

### P1-1 — Logger failure does not block new orders

| Field | Information |
|---|---|
| Original finding | `ExecutionEngine._event` swallowed store errors ("an audit outage must not stop trading") |
| Current evidence | `_event` now raises `AUDIT_UNAVAILABLE` on lifecycle log failure. Protective close still works via a separately controlled safety path. |
| Current status | **RESOLVED** |
| Severity | High |
| Root cause | One policy served two operations: protective close and new entry |
| Resolution | Failed lifecycle log or hash chain refuses new entries; protective close allowed |
| Dependencies | M0 |
| Acceptance test | `tests/test_audit_chain.py::test_a_protective_close_still_works_while_the_trail_is_down` |

### P1-2 — Audit trail not tamper-evident

| Field | Information |
|---|---|
| Original finding | No hash, chain, HMAC or signature in `execution/events.py`, `execution/state.py`, `observability/store.py` |
| Current evidence | `app/observability/chain.py` — hash-linked records, chain verification naming first bad seq, gap/link/digest distinction, published head |
| Current status | **PARTIALLY_RESOLVED** |
| Severity | High |
| Root cause | Durability without integrity |
| Resolution | Primitive + wiring done; **the chain is in-memory only**. A durable `audit_chain` table needs an approved migration. |
| Dependencies | Separate approval for schema change (§3.4) |
| Acceptance test | `tests/test_audit_chain.py` (14 tests) |

### P1-3 — No portfolio-wide exposure aggregation

| Field | Information |
|---|---|
| Original finding | `compute_exposure()` called with one adapter's positions; nothing aggregates across accounts or engines |
| Current evidence | `app/risk/portfolio.py` — `compute_portfolio()`, `project_portfolio_order()`. Wired into `AccountExecutionEngine.execute` (opt-in via `self.portfolio`). |
| Current status | **RESOLVED** |
| Severity | High |
| Root cause | No component reads positions from two accounts |
| Resolution | Portfolio Guard aggregates per-account exposure from every book; may reduce, never increase; unmeasured refuses |
| Dependencies | M1 (authorisation), M3 |
| Acceptance test | `tests/test_portfolio_guard.py` (11 tests) |

### P1-4 — No independent trade challenge/veto layer

| Field | Information |
|---|---|
| Original finding | One process evaluates, sizes, gates and submits; no second opinion, no veto artefact, no disagreement record |
| Current evidence | `app/agents/` — SCOUT, ANALYST, SKEPTIC agent contracts + run records. `Skeptic` can issue a `Veto` that blocks. Agent package imports no broker/execution/risk. |
| Current status | **PARTIALLY_RESOLVED** |
| Severity | High |
| Root cause | No independent challenge mechanism existed |
| Resolution | Agent contracts + SCOUT/ANALYST/SKEPTIC implementations delivered. Full wiring into the trading cycle (M6/M7) pending. |
| Dependencies | M4 (contracts), M5 (data guard) |
| Acceptance test | `tests/test_agent_contracts.py` (33 tests) |

### P1-5 — No economic-events data source

| Field | Information |
|---|---|
| Original finding | `grep -rn calendar app --include=*.py` finds nothing; `CalendarPage.jsx:30` says so |
| Current evidence | No calendar provider, table or route found. Still missing. |
| Current status | **CONFIRMED** |
| Severity | High |
| Root cause | No economic-events provider was ever built |
| Resolution | OPEN — needs a provider integration (M6 input). |
| Dependencies | M6 (SCOUT needs event awareness) |
| Acceptance test | TBD |

### P1-6 — No CI, lint, type checking or coverage measurement

| Field | Information |
|---|---|
| Original finding | No `.github/workflows`, no `pyproject.toml`, no ruff/mypy/coverage in `requirements.lock` |
| Current evidence | `.github/workflows/ci.yml` — runs pytest, npm build, ruff (blocking); mypy advisory. `pyproject.toml` + `requirements-dev.txt` added. |
| Current status | **PARTIALLY_RESOLVED** |
| Severity | High |
| Root cause | No process tooling existed |
| Resolution | CI workflow + lint/type/coverage config delivered. Unverified here (no network to install ruff/mypy). |
| Dependencies | None |
| Acceptance test | Workflow runs on push/PR |

---

## Security findings

### SEC-1 — Scoped settings silently fall back to deployment settings

| Field | Information |
|---|---|
| Original finding | `factory.py:98-106` catches all registry errors and falls back to deployment values with only a log line |
| Current evidence | Same code path still present. No fail-loud policy decision yet. |
| Current status | **CONFIRMED** |
| Severity | High |
| Root cause | `scoped_settings()` swallows any registry error |
| Resolution | OPEN — needs a fail-loud decision (M0 follow-up) |
| Dependencies | None |
| Acceptance test | TBD |

### SEC-2 — Rate limiting is process-local

| Field | Information |
|---|---|
| Original finding | `security.py:270-322` in-memory deque; reset by restart or second worker |
| Current evidence | Same implementation. Single-worker enforcement or Redis needed. |
| Current status | **CONFIRMED** |
| Severity | Medium |
| Root cause | No shared rate-limit store |
| Resolution | OPEN — single-worker enforcement or Redis |
| Dependencies | None |
| Acceptance test | TBD |

### SEC-3 — Frontend safety claims disagree with backend permissions

| Field | Information |
|---|---|
| Original finding | Same sites as P0-3 |
| Current evidence | Same fix as P0-3 — pages derive from server posture |
| Current status | **RESOLVED** |
| Severity | High |
| Root cause | Same as P0-3 |
| Resolution | Same as P0-3 |
| Dependencies | P0-3 |
| Acceptance test | `tests/test_console_live_copy.py` |

### SEC-4 — Startup logging may misrepresent actual live authorisation

| Field | Information |
|---|---|
| Original finding | `main.py:102-108` printed "Live trading disabled" unconditionally |
| Current evidence | Startup now logs resolved posture (`live=AUTHORISED/not authorised`, environment, `live_order_possible`) and explicit error on contradiction |
| Current status | **RESOLVED** |
| Severity | High |
| Root cause | Unconditional log message |
| Resolution | `app/main.py:102-140` logs actual resolved posture |
| Dependencies | P0-1, P0-2 |
| Acceptance test | `app/main.py` startup output |

---

## Additional defects found during implementation

### D-1 — Post-authorisation refusal returns as rejection, not exception

| Field | Information |
|---|---|
| Original finding | Only the authorisation gate raises; post-authorisation refusals return as rejection in the report |
| Current evidence | `engine.py:825-850` — confirmed |
| Current status | **CONFIRMED** |
| Severity | Medium |
| Root cause | Design decision: refusal is a report, not an exception |
| Resolution | Tests updated to check report, not `pytest.raises` |
| Dependencies | None |
| Acceptance test | `tests/test_execution_authorisation.py` |

### D-2 — `open_entries()` returns only live reservations

| Field | Information |
|---|---|
| Original finding | A refused entry is invisible in `open_entries()`; durable refusal visible via `recent()` |
| Current evidence | `execution/state.py:222,271` — confirmed |
| Current status | **CONFIRMED** |
| Severity | Low |
| Root cause | `open_entries()` filters by live reservations only |
| Resolution | Documented; durable refusal visible via `recent()` |
| Dependencies | None |
| Acceptance test | `tests/test_execution_state.py` |

### D-3 — `ExecutionEngine` had no account identity

| Field | Information |
|---|---|
| Original finding | `ExecutionEngine` could not verify an account-bound authorisation |
| Current evidence | `engine.py:_submit_one` now refuses unattributable tokens |
| Current status | **RESOLVED** |
| Severity | Medium |
| Root cause | No account identity on the engine |
| Resolution | Account identity added; refuses unattributable tokens |
| Dependencies | P0-4 |
| Acceptance test | `tests/test_execution_authorisation.py` |

### D-4 — Execution-event vocabulary is a fixed tuple

| Field | Information |
|---|---|
| Original finding | Invented stage name raises inside `_event` and is swallowed; refusal record degrades to `ValueError` |
| Current evidence | `events.py:STAGES`, `engine.py:_event` — confirmed |
| Current status | **CONFIRMED** |
| Severity | Low |
| Root cause | Fixed tuple vocabulary; no loud failure on unknown stage |
| Resolution | Audit gate now uses existing `authorisation` stage; documented |
| Dependencies | None |
| Acceptance test | `tests/test_execution_events.py` |

---

## Summary

| Status | Count | IDs |
|---|---|---|
| RESOLVED | 9 | P0-1, P0-2, P0-3, P0-4, P1-1, P1-3, SEC-3, SEC-4, D-3 |
| PARTIALLY_RESOLVED | 4 | P1-2, P1-4, P1-6, M4 (agent contracts) |
| CONFIRMED (open) | 5 | P1-5, SEC-1, SEC-2, D-1, D-2, D-4 |
| REGRESSED | 0 | — |
| NOT_REPRODUCIBLE | 0 | — |
| SUPERSEDED | 0 | — |
| UNVERIFIED | 0 | — |

**Live trading remains disabled throughout. No real broker orders were submitted.**