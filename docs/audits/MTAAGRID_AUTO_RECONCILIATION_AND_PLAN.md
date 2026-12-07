# MtaaGrid Auto — Audit Reconciliation, Discrepancy Register and Implementation Plan

**Date:** 2026-12-07
**Source audit:** `docs/audits/MTAAGRID_AUTO_MULTI_AGENT_ARCHITECTURE_AUDIT.md` (commit `cd7c810`)
**Reconciliation commit base:** `cd7c810` (unmodified when Phase One ran)
**Scope:** verify, reconcile, plan, then implement — safety first, no live trading, no real
orders, no weakened controls.

---

## Phase One — reconstructed state (independently verified)

Every claim below was re-derived from the checkout, not copied from the audit.

| # | Item | Verified state |
|---|---|---|
| 1 | Branch / HEAD | `main` at `cd7c810`, in sync with `origin/main`, tree clean apart from this folder |
| 2 | Backend size | 158 files, 50,974 lines |
| 3 | Tables / migrations | 27 tables (`app/db/models.py`), 21 migrations (head `0021`) |
| 4 | API | 21 routers, 163 handlers |
| 5 | Tests | 114 files, 1,596 test functions, **1,685 collected, all passing (exit 0)** before any change |
| 6 | Runtime posture (as found) | `TRADING_MODE=paper`, **`LIVE_TRADING_ENABLED=true`**, `EXECUTION_LAYER_ENABLED=true`, **`EXECUTION_ENVIRONMENT=live`**, `MT5_SIMULATED=false`, `CTRADER_EXECUTION_SIMULATED=false`, `CTRADER_DEMO_AUTOTRADE_ENABLED=false` |
| 7 | Resolved authorisation (as found) | `live_trading_permitted=true`, `live_allowed=true`, `broker_order_capable=true`, `acknowledgement_ok=true` |
| 8 | Operational barriers found | global kill switch engaged (`'operator emergency stop'`); both active accounts demo with `live_authorisation_state=not_requested`; autotrade opt-in off |
| 9 | Financial DB | PostgreSQL; 4 `trading_accounts` (2 deleted/revoked), 13 `execution_events`, 113 `settings_audit`, 1 `users`, `configuration_entries=0` |
| 10 | CI / lint / types / coverage | **none** |

**Nothing had changed since `cd7c810`**, so the audit's findings remained the correct
starting reference.

---

## Phase Two — discrepancy register

Status: **CONFIRMED** still exists as reported · **PARTIALLY_RESOLVED** · **RESOLVED** gone
and proven by test · **REGRESSED** · **NOT_REPRODUCIBLE** · **SUPERSEDED** · **UNVERIFIED**.

| ID | Original finding | Evidence as verified *before* any change | Status | Severity |
|---|---|---|---|---|
| P0-1 | Live-authorisation config discrepancy | `.env` carried `LIVE_TRADING_ENABLED=true` + `EXECUTION_ENVIRONMENT=live`; resolved `live_allowed=true`, `live_blocking_reasons=[]` | **CONFIRMED** | Critical |
| P0-2 | `TRADING_MODE` not enforced in the execution path | `grep -rn trading_mode app/execution app/engines app/broker` → one docstring; `is_safe` ignored the label | **CONFIRMED** | Critical |
| P0-3 | Frontend hardcodes false live-safety statements | `panels.jsx:221,223,242`, `SettingsCentre.jsx:312` while the same page renders `livePermitted` | **CONFIRMED** | Critical |
| P0-4 | No verifiable execution authorisation | `app/execution/` had policy only; decision and submission share `_submit_one` | **CONFIRMED** | Critical |
| P1-1 | Logger failure does not block new orders | `engine.py:426` "an audit outage must not stop trading" | **CONFIRMED** | High |
| P1-2 | Audit trail not tamper-evident | no `hashlib`/`hmac`/`prev_hash` in the audit modules | **CONFIRMED** | High |
| P1-3 | No portfolio-wide exposure aggregation | `compute_exposure()` called with one adapter's positions | **CONFIRMED** | High |
| P1-4 | No independent challenge/veto layer | no skeptic, no veto or decision records | **CONFIRMED** | High |
| P1-5 | No economic-events source | no calendar code; `CalendarPage.jsx:30` says so | **CONFIRMED** | High |
| P1-6 | No CI / lint / types / coverage | no workflows, no `pyproject.toml`, no tooling | **CONFIRMED** | High |
| SEC-1 | Scoped settings silently fall back | `factory.py:98-106` catches everything, logs a warning | **CONFIRMED** | High |
| SEC-2 | Rate limiting is process-local | `security.py:270-322` in-memory deque | **CONFIRMED** | Medium |
| SEC-3 | Frontend claims disagree with backend | same sites as P0-3 | **CONFIRMED** | High |
| SEC-4 | Startup logging misrepresents live authorisation | `main.py:102-108` printed "(live trading disabled)" unconditionally | **CONFIRMED** | High |

### Root causes

* **P0-1/P0-2** — label and environment were separate settings, and only one direction was
  guarded (`TRADING_MODE=live` refused without the conjunction; `paper` refused nothing).
  Nothing in the execution path read the label, so "paper" described the deployment without
  constraining it.
* **P0-3/SEC-3** — safety copy was written once as a literal, never derived from the server's
  posture; the static honesty test listed eleven retired sentences and missed these two, so
  the guard passed while the page lied.
* **P0-4** — the risk decision and the submission were one object graph: no artefact existed
  to issue and verify.
* **P1-1** — one policy served two different operations: a protective close (must never be
  blocked) and a new entry (must be attributable).
* **P1-2/SEC-1/SEC-2/SEC-4** — durability without integrity, verification, or a fail-loud
  default.

### Additional defects found during implementation

| ID | Defect | Evidence |
|---|---|---|
| D-1 | A post-authorisation refusal returns as a **rejection in the report**, not an exception (only the authorisation gate raises); tests expecting `pytest.raises` were written against the real contract instead | `engine.py:825-850` |
| D-2 | `open_entries()` returns only live reservations, so a refused entry is invisible there; the durable refusal is visible via `recent()` | `execution/state.py:222,271` |
| D-3 | `ExecutionEngine` had no account identity, so it could not verify an account-bound authorisation; it now refuses an unattributable token rather than verifying it against itself | `engine.py:_submit_one` |
| D-4 | The execution-event vocabulary is a **fixed tuple** (`events.py:55`); an invented stage name does not fail loudly, it raises inside `_event` and is swallowed, so the refusal record degrades to a `ValueError` and the original reason is lost. Found while wiring M2: the audit gate now uses the existing `authorisation` stage | `events.py:STAGES`, `engine.py:_event` |



### Resolution status after this assignment

| ID | Resolution | Acceptance test | Status now |
|---|---|---|---|
| P0-1 | Deployment set to the intended posture (`LIVE_TRADING_ENABLED=false`, `EXECUTION_ENVIRONMENT=demo`) with a timestamped `.env` backup; the contradictory combination now **refuses to boot** (`validate_safety` → `paper_live_conflict_reasons`) | `tests/test_trading_mode_gate.py::test_the_contradiction_refuses_to_boot` | **RESOLVED** |
| P0-2 | `ExecutionAuthorisation` gained `trading_mode`; `permits(LIVE)`/`require(LIVE)` require the label; `is_safe` refuses a contradictory label; `describe()` publishes `live_execution_allowed` | `test_trading_mode_gate.py` (9 tests) + `test_a_paper_label_refuses_a_live_connect_through_the_api` | **RESOLVED** |
| P0-3 | Both pages derive the live verdict from `/api/settings` posture; the two retired sentences were added to `STALE_CLAIMS`; a new static test requires `live_execution_allowed` to be read | `tests/test_console_live_copy.py` (new test) | **RESOLVED** |
| P0-4 | `app/execution/authorisation_token.py`: Ed25519-signed, 30 s, single-use, bound to account/broker/environment/instrument/direction/volume/SL/TP/spread/client-order-id, with 19 stable refusal codes; wired into both executors | `tests/test_execution_authorisation.py` (37 tests) | **RESOLVED** (issuer is M7) |
| P1-1 | A failed lifecycle log **or** hash chain refuses new entries (`AUDIT_UNAVAILABLE`); a protective close still works | `tests/test_audit_chain.py::test_a_protective_close_still_works_while_the_trail_is_down` | **RESOLVED** |
| P1-2 | `app/observability/chain.py`: hash-linked records, chain verification naming the first bad `seq`, gap/link/digest distinction, published head | `tests/test_audit_chain.py` (14 tests) | **PARTIALLY_RESOLVED** — primitive + wiring done; **the chain is in-memory only**. A durable `audit_chain` table needs a migration, which §3.4 requires separate approval for, and none was created or applied |
| P1-3 | — | — | **OPEN** (M3) |
| P1-4 | — | — | **OPEN** (M6) |
| P1-5 | — | — | **OPEN** (M6) |
| P1-6 | — | — | **OPEN** (M-later; a workflow file is additive and safe) |
| SEC-1 | — | — | **OPEN** (M0 follow-up; needs a fail-loud policy decision) |
| SEC-2 | — | — | **OPEN** (single-worker enforcement or Redis) |
| SEC-3 | Same fix as P0-3 | `test_console_live_copy.py` | **RESOLVED** |
| SEC-4 | Startup now logs the resolved posture (`live=AUTHORISED/not authorised`, environment, `live_order_possible`) and an explicit error on the contradiction | `app/main.py:102-140` | **RESOLVED** |

---

## Phase Three — implementation plan (dependency-aware)

Safety precedes intelligence. Nothing below relaxes the live conjunction.

| Milestone | Objective | Depends on | Status |
|---|---|---|---|
| **M0** Safety baseline | Enforce paper-only; enforce the label in the execution path; refuse the contradictory config at boot; honest console and startup logs | — | **DELIVERED** |
| **M1** Execution governance | Signed, single-use, expiring authorisation; executor verifies 12 checks | M0 | **DELIVERED** (issuance by the supervisor in M7) |
| **M2** LOGGER hardening | Hash-linked trail; audit failure blocks entries, allows closes | M0, M1 | **DELIVERED (in-memory only)** — hash-linked, verifiable, and wired into the entry gate. **No table, no migration, no schema change**: durability across restarts is the outstanding half of P1-2 and needs an approved migration |
| **M3** PORTFOLIO GUARD | Deterministic aggregate exposure across accounts/engines; may reject/reduce, never increase | M1 | **PLANNED** |
| **M4** Agent contracts | Strict proposal/challenge/veto schemas + `agent_runs` records; AI optional | M1 | **PLANNED** |
| **M5** DATA GUARD | One central verdict: PASS/BLOCKED/ERROR/TIMEOUT | M4 | **PLANNED** |
| **M6** SCOUT / ANALYST / SKEPTIC | Proposal, analysis, challenge, veto (veto blocks; no override) | M4, M5 | **PLANNED** |
| **M7** SUPERVISOR | Deterministic cycle: stage order, timeouts, validation, sole issuer of authorisations | M1–M6 | **PLANNED** — *the brief was truncated at this milestone, so its remaining stages are not implemented* |

### Why M0/M1/M2 came first

* **M0** is the only milestone that addresses *the deployment as it exists*. Leaving a
  live-capable, paper-labelled configuration in place to go and build agents would have
  been the wrong order: the agents would have been added on top of an unguarded seam.
* **M1** makes the seam real. Until an authorisation can be verified, "the supervisor
  authorised it" is a claim with nothing behind it.
* **M2** makes the record trustworthy. An authorisation chain whose audit trail can be
  edited is only half a control.


---

## What was implemented (M0 → M2), file by file

| File | Change | Why |
|---|---|---|
| `app/config.py` | `paper_live_conflict_reasons`; `is_safe` refuses a contradictory label; `execution_authz_key`; `execution_authorisation_required` | The label must be able to *fail* a deployment, not only describe it |
| `app/safety.py` | Boot validation refuses the contradiction; `safety_status` publishes it | A config that cannot boot cannot trade |
| `app/execution/authorisation.py` | `trading_mode` field, `trading_mode_allows_live`, `live_execution_allowed`, `TRADING_MODE_LOCKED`, richer `describe()` | Second, independent half of the label gate, at submission time |
| `app/main.py` | Startup logs the **resolved** posture; explicit error on contradiction | SEC-4 |
| `app/api/routes_settings.py` | Posture payload gains `trading_mode_allows_live`, `live_execution_allowed`, `paper_live_conflict_reasons` | The console must read what the server resolved |
| `frontend/src/pages/settings/panels.jsx` | Live card derived from the posture, with the reason it is refused | P0-3 / SEC-3 |
| `frontend/src/pages/settings/SettingsCentre.jsx` | Permission-matrix row derived from the posture | P0-3 / SEC-3 |
| `app/execution/authorisation_token.py` *(new, ~700 lines)* | Ed25519 authority + token + 12-check verifier + 19 refusal codes + single-use registry | P0-4 / M1 |
| `app/execution/engine.py` | Authorisation verification before the broker call; audit gate (`AUDIT_UNAVAILABLE`); chain mirror in `_event`; `account_id` identity | M1 + M2 |
| `app/execution/account_engine.py` | Same verification for the per-account path, bound to that account | M1 |
| `app/observability/chain.py` *(new)* | Hash-linked records, verification, published head, per-stream chains | P1-2 / M2 |
| `tests/test_trading_mode_gate.py` *(new, 9)* | Proves the three label guards, including the engine-level refusal | M0 |
| `tests/test_execution_authorisation.py` *(new, 37)* | One test per refusal code, tamper detection per bound field, expiry/skew, single use | M1 |
| `tests/test_audit_chain.py` *(new, 14)* | Alter/delete/reorder detection + block-entries/allow-closes policy | M2 |
| `tests/test_console_live_copy.py` | Two retired sentences added; a new test requires the posture fields | P0-3 |
| `tests/test_autotrader_api.py` | `_permit_live` now sets the label; new HTTP test for `TRADING_MODE_LOCKED` | M0 |
| `tests/test_live_enablement.py` | `permitted()` models an honest live deployment | M0 |
| `.env` | `LIVE_TRADING_ENABLED=false`, `EXECUTION_ENVIRONMENT=demo`; `.env.backup-20261207-154514` kept | §3.1 posture |

### The safety invariant this change establishes

```
an order can be sent only if ALL of:
  1. the deployment conjunction holds            (AM-1, unchanged)
  2. TRADING_MODE names live                     (M0 — NEW)
  3. the layer gates permit the mode             (AM-1, unchanged)
  4. the kill switch is released (global+account)(unchanged)
  5. the account is registered, in that mode,
     and (for live) individually authorised       (AM-4, unchanged)
  6. the audit trail is available                (M2 — NEW for entries)
  7. a signed, unexpired, unused authorisation
     matches this exact order                    (M1 — NEW for live; opt-in for demo)
```

Point 2 cannot be satisfied by a paper deployment **at all**: boot validation refuses the
contradiction, and the submission path refuses the label. Point 7 is mandatory for live
today and for demo once the supervisor exists.

---

## What is deliberately *not* done, and why

| Not done | Reason |
|---|---|
| No live order, no live authorisation, no account live-authorised | §3.2 — forbidden by the brief |
| Global emergency stop left **engaged** | §3.1 — release requires the operator's explicit authorisation |
| No migration run against the staging database | §3.4 — a schema change needs separate approval; the chain runs in memory meanwhile, and no existing table was altered |
| `EXECUTION_AUTHORISATION_REQUIRED` left `false` | The issuer (SUPERVISOR) arrives in M7; requiring tokens for demo today would refuse every demo order with no way to obtain one. **Live is already mandatory** |
| Portfolio guard, agents, SCOUT/ANALYST/SKEPTIC, DATA GUARD | Later milestones; the brief was truncated at M7 |
| CI workflow file | Additive and safe, but it belongs with the M-later testing work; flagged as open |

---

## Verification

| Check | Result |
|---|---|
| Baseline before any change | **1,685 passed, exit 0** |
| `tests/test_trading_mode_gate.py` | **9 passed** |
| `tests/test_execution_authorisation.py` | **37 passed** |
| `tests/test_audit_chain.py` | **14 passed** |
| Full suite after the change | **1,748 passed, 0 failed, 0 skipped, exit 0** (`/tmp/m12_full2.log`; 1,685 + 63 new) |
| `npm run build` (two JSX files changed) | **clean**, built in 5.67 s |
| Deployment posture, resolved | `trading_mode=paper`, `live_trading_enabled=false`, `live_trading_permitted=false`, `live_allowed=false`, `live_execution_allowed=false`, `environment=demo`, `demo_allowed=true`, boot validation **passed** |
| Global kill switch | **still engaged** (`operator emergency stop`) — untouched |
| Staging database written by the suite? | **No** — `tests/conftest.py` pins `DATABASE_URL` to a sqlite test file with `APP_ENV=test`; all database access in this assignment was read-only (`default_transaction_read_only=on`) |
| Broker sessions opened / orders submitted | **none** — every execution test uses the in-memory/simulated adapters |
| `.env` change | two keys only, with `.env.backup-20261207-154514` preserved |

### Tests changed rather than added — and why that is not weakening

| Test | Change | Justification |
|---|---|---|
| `test_execution_events.py::test_an_audit_failure_never_blocks_the_order` → `..._blocks_a_new_entry_and_says_why` | The old assertion ("an audit outage must not stop a valid order") is exactly the P1-1 finding. It now asserts the entry is refused **and** that a durable rejected row exists **and** that no position opens — strictly more safety assertions than before | M2 requires "audit failure must block new entries" |
| `test_execution_events.py::test_a_close_still_works_while_the_trail_is_down` *(new)* | Proves the half of the old intent worth keeping: a protective close is never blocked | M2 requires a separately controlled safety path |
| `test_live_enablement.py::permitted()` | Now sets `trading_mode="live"` | The helper described an unsafe deployment (paper label, live conjunction); the new rule refuses to boot it |
| `test_autotrader_api.py::_permit_live()` | Adds the label | Same reason; plus a new test proves the paper label yields `403 TRADING_MODE_LOCKED` |
| `test_console_live_copy.py` | Two retired sentences added to `STALE_CLAIMS`; a new test requires the posture fields | The guard's inventory was incomplete (P0-3) |



---

## Second delivery — M3, M7 and P1-6 (after the posture was confirmed)

The operator confirmed the deployment is a **live host with paper/demo trading**, and
that the safe flags stay as M0 left them (`live_allowed=false`, `demo_allowed=true`).
That settled the remaining order of work: the capability milestones that make the
platform *governable* before any intelligence is added.

### P1-6 — CI, lint, types, coverage · **DELIVERED (partially verifiable here)**

| Artefact | What it does |
|---|---|
| `.github/workflows/ci.yml` | Runs on every push/PR. **Blocking:** `pytest`, `npm run build`, `ruff`. **Advisory:** `mypy` (the repository predates type checking, so the check starts on the four modules written for it). Coverage is reported and uploaded with **no invented floor** |
| `pyproject.toml` | The decision the repo never made: ruff rule set (`E,F,I,UP,B`, documented per-file ignores), mypy scoped to `app/execution/authorisation_token.py`, `app/observability/chain.py`, `app/risk/portfolio.py`, `app/execution/supervisor.py`, and coverage settings |
| `requirements-dev.txt` | Dev-only tooling, layered on `requirements.txt`, so the production lock is untouched |

**Honest limitation:** this environment has no network, so `ruff`, `mypy` and
`pytest-cov` could not be installed or run here. Their configuration is therefore
**unverified**; the two blocking gates I *could* verify (pytest, vite build) are the two
that protect the code today. The workflow says so in its header rather than implying a
green run that never happened.

### M3 — PORTFOLIO GUARD · **DELIVERED**

`app/risk/portfolio.py`, wired into `AccountExecutionEngine.execute` (opt-in via
`self.portfolio`, so no existing engine changes behaviour).

| Property | How it is guaranteed |
|---|---|
| Sees the aggregate | `compute_portfolio(books)` aggregates per-account exposure from **every** book, and splits it by account, symbol, currency leg and environment |
| Reuses existing maths | per-account notional comes from `compute_exposure()` and `conversion_rate()`, so the two layers cannot disagree about a rate |
| May reduce, never increase | `project_portfolio_order` returns `min(requested, room)`; a test asserts the returned volume never exceeds the requested one |
| Unmeasured is not zero | an unpriced symbol, a foreign-currency book, or a position with no stop is **named**, and a book whose currency cannot be converted refuses the order (`PORTFOLIO_UNMEASURED`) |
| A risk breach is not "reduced" | an aggregate open-risk breach refuses outright; shrinking lots to fit a risk cap is the sizing layer's job |
| Reads at the moment of the order | `books` is a callable, so the guard cannot authorise today's trade with yesterday's portfolio |

**Bug found by its own tests, and fixed:** an uncappable portfolio (unknown equity) was
still returning `ok=True` with a reduced volume, because the reduce branch did not know
the cap was unmeasurable. `uncappable` now refuses.

### M7 — SUPERVISOR · **DELIVERED (cycle orchestration + sole issuer)**

`app/execution/supervisor.py`. Scope stated explicitly because two things here are called
"supervisor": `app/engines/supervisor.py` owns engine **processes**; this owns one
account's **cycle**.

| Property | How it is guaranteed |
|---|---|
| Fixed stage order | `data → proposal → risk → portfolio → authorisation → execution`, with each stage a typed `StageVerdict` |
| A refusal stops the cycle | no later stage runs, and **no token is minted** |
| Timeouts | each stage runs under `stage_timeout_seconds`; a timeout is `status=timeout`, never an approval |
| One cycle per account | single-flight claim/release; a second concurrent cycle returns `CYCLE_IN_PROGRESS` |
| Only issuer | it holds the `ExecutionAuthorisationAuthority`; the token is issued **after** the portfolio guard, so a reduction lands **in the token**, not only in the request |
| Cannot be bypassed | the execution stage hands the token to the executor, which re-verifies and refuses on any mismatch |

The stages are **injected callables**, so the supervisor imports no broker, adapter or
strategy: it orchestrates, it does not decide what to trade. That is why it is testable
without a market, and why it can be wired into `engines/worker.py` in a later,
separately-reviewed step rather than silently changing every engine today.

### Verification

| Check | Result |
|---|---|
| `tests/test_portfolio_guard.py` | **11 passed** |
| `tests/test_trading_supervisor.py` | **14 passed** |
| Full suite | **1,773 passed, 0 failed, 0 skipped, exit 0** |
| `npm run build` | clean |

### Still open, unchanged by this delivery

P1-4 (independent challenge / veto — M6), P1-5 (economic-events source — M6's input),
SEC-1 (silent scoped-settings fallback), SEC-2 (process-local rate limiting), M4 (agent
contracts), M5 (DATA GUARD), and the durable half of P1-2 (hash chain persistence, which
needs an approved migration). The supervisor exists but is not yet wired into
`engines/worker.py`; that wiring is the next reviewed change, not a silent one.


---

## Third delivery — the supervisor is wired into the live path

M7 built the supervisor; a supervisor nothing calls is a library, not a control. This
wiring puts every engine cycle through it, behind one switch.

### What changed

| File | Change |
|---|---|
| `app/execution/account_engine.py` | `decide(signal, context)` extracted (so the authorised size is known *before* a token exists); `execute(..., decision=, authorised_volume=)`; the token is now compared against **the volume actually sent**, not the gate's original size; the internal portfolio guard is skipped when the supervisor already applied it |
| `app/engines/worker.py` | `cycle_supervisor` parameter and `_act_supervised()`; the direct path is untouched when no supervisor is supplied |
| `app/engines/factory.py` | Builds the supervisor when the deployment asks for it, sharing the execution engine's portfolio guard |
| `app/config.py` | `SUPERVISED_CYCLES_ENABLED` (default **false**), `CYCLE_STAGE_TIMEOUT_SECONDS` (default 5) |
| `app/execution/supervisor.py` | `CycleRequest.reference_price` — the portfolio caps are measured at the **entry**, not the take-profit (a real bug: the target would have inflated notional by the reward multiple) |
| `app/execution/authorisation_token.py` | One process-stable ephemeral key when a deployment has no secret at all, so issuer and verifier can agree |
| `tests/test_supervised_worker.py` *(new, 6)* | Drives `EngineWorker.tick()` through the supervisor |

### The two bugs the wiring exposed

1. **The cycle reported "executed" for an order the broker never saw.** The worker's
   execution stage returned the executor's `to_dict()`, and a mapping without an `ok`
   flag reads to `_refusal()` as a *pass*. The stage now converts a non-submitted
   outcome into an explicit `(code, message)` refusal. This is exactly the class of bug
   the wiring was supposed to find: the supervisor's own success criterion was too
   generous.
2. **Issuer and verifier could hold different keys.** With no deployment secret,
   `_derive_key()` generated a *fresh* key per call, so every supervised order was
   refused with `AUTHORISATION_BAD_SIGNATURE`. There is now one process-stable
   ephemeral key plus a warning, and the factory passes the *same* config object to the
   authority and the execution engine so the derivation is shared.

### The live path, before and after

```
BEFORE   worker.tick → _act → AccountExecutionEngine.execute
                                gate → exposure → portfolio → reserve → broker

AFTER    worker.tick → _act → decide()  ─────────────┐
                              supervisor.run:        │
                                data  (tick's data)  │
                                proposal (signal)    │
                                risk   (the decision)│
                                portfolio (reduce)   │
                                authorisation (SIGN) ┘
                                execution → execute(decision=…, authorised_volume=token.volume,
                                                     authorisation=token)
                                              verify token → reserve → broker
```

The gate is evaluated **once** (in `decide()`), so the token cannot disagree with a
second evaluation; the executor still rejects any mismatch between the token and the
order it is about to send.

### Enabled on this deployment

`.env` now carries `SUPERVISED_CYCLES_ENABLED=true` (previous file preserved as
`.env.backup-*`). Set it to `false` to return to the direct path; nothing else changes.
`.env.example` documents it as **off** by default.

### Verification

| Check | Result |
|---|---|
| `tests/test_supervised_worker.py` | **6 passed** |
| `tests/test_engine_worker.py`, `test_account_engine.py`, `test_paper_engine.py` | passed (the direct path is unchanged) |
| Full suite | recorded in the delivery message |
| Deployment posture | `live_trading_enabled=false`, `execution_environment=demo`, `live_allowed=false`, kill switch still engaged |


---

## Fourth delivery — M5 DATA GUARD

The last deterministic layer. With the cycle wired, the supervisor's `data` stage had
nothing authoritative to ask: it asserted the tick's own boolean. Data integrity was
checked in three places with three vocabularies — `market_data/quality.py` (candles),
`risk/gate.py` (spread, quote age, gaps) and `engines/policies.py` (stale feed, lost
session) — so "the data is fine" was an inference from three silences.

### `app/market_data/guard.py`

One adjudicator, reusing the existing primitives rather than re-deriving them. It
returns exactly four statuses and one of seventeen stable codes:

| Status | Meaning |
|---|---|
| `PASS` | every check passed; the data may be used |
| `BLOCKED` | a check failed, with the code that names it |
| `ERROR` | the evaluation itself failed — never an approval |
| `TIMEOUT` | the caller's deadline was exceeded — never an approval |

Checks, in order: symbol supported · timeframe supported · frame present (and long
enough) · timestamps timezone-aware · timestamps ordered · no duplicates · OHLC
integrity · gaps (reported always, **blocked only when the caller's policy says so**) ·
staleness (only when a reference clock is supplied) · session · feed health · quote
present/valid · spread measurable and inside the limit.

Two rules make it worth having:

1. **Only PASS approves.** A parameterised test asserts that each failure mode returns
   `ok is False`.
2. **Unmeasured is not zero.** A quote without a known pip size cannot be measured, so
   the spread check *refuses* rather than passing.

### Wiring

`EngineWorker._evaluate` now judges the bar series **before** the strategy runs, and a
failed verdict produces no signal — the guard is not advisory. The verdict is stored on
the worker, and the supervised cycle's `data` stage reports it, so there is one opinion
per tick rather than two.

Staleness is **opt-in** (`DATA_GUARD_STALENESS`, default false): a backfill or a replay
legitimately carries old bars, and judging them stale would refuse every cycle of it.
Structural integrity is always judged, and the existing feed-level staleness policy in
`engines/policies.py` still owns "the feed has gone quiet".

### Verification

| Check | Result |
|---|---|
| `tests/test_data_guard.py` | **32 passed** |
| Full suite | **1,811 passed, 0 failed, 0 skipped, exit 0** (1,779 before; 32 new) |
| Deployment posture | unchanged (`paper`, `live_allowed=false`, demo environment, kill switch engaged) |

