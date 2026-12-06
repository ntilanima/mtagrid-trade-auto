# MT5 transport via a third-party managed provider — scope

**Status:** P1 and P2 in progress — the provider **bridge** and its contract
harness are implemented and tested against a sealed provider seam; the real vendor
client is outstanding. See `docs/MT5_PROVIDER.md` for what runs today.
**Amends:** nothing. Article 1 and Article 4 are unaffected by a *plan*; they would
constrain the implementation.
**Companion:** `docs/CONSTITUTION.md` (Art. 1.9, 4.4, 4.5) · `docs/mt5/SECURITY.md`
· `docs/MT5_BRIDGE.md` · `deploy/cloud-bridge/README.md` · `docs/EXECUTION.md`

---

## 1. What is being scoped, and what is not

A **third MT5 transport**: instead of (or beside) a Windows gateway you operate,
the platform reaches MT5 through a managed provider (MetaApi-class: a hosted
terminal service reachable over HTTPS/WebSocket) that holds the MT5 login and
runs the terminal.

| | This plan | Not this plan |
| --- | --- | --- |
| A provider-hosted terminal that the app talks to through a new transport | ✅ | |
| Any change to the ten-condition conjunction, the risk gate, the ledger or the kill switch | ❌ | |
| Funding, deposits, withdrawals, transfers | ❌ | forbidden at every configuration (Art. 1.9) |
| Provider-side strategy, signals or risk | ❌ | the provider is a terminal, like the bridge |
| Replacing cTrader | ❌ | cTrader already needs no Windows host |
| A per-account choice of transport (some accounts on the gateway, some on the provider) | ⚠️ deferred — see D3 | |

**Why anyone would want it.** The cloud-gateway path (`deploy/cloud-bridge/`)
still needs a Windows instance and an interactive session. A provider removes
that operation entirely, at the cost of a subscription and of handing the MT5
password to a third party. That trade is the subject of this document.

## 2. The contract already exists — and it is transport-agnostic

Everything the application needs from an MT5 transport is already expressed by
`app/broker/mt5_gateway.py` and asserted by `app/broker/mt5_account.py`. A
provider adapter must satisfy **this** contract, not a new one:

| Operation | HTTP surface | Semantics that must survive |
| --- | --- | --- |
| start/stop a session | `POST`/`DELETE /accounts/{id}` | identity is fixed per session; a different login on a running id is `SESSION_CONFLICT` |
| session list/cap | `GET /accounts` | `{sessions, max_sessions}` |
| account state | `GET /accounts/{id}/status`, `/account` | `is_demo` (or `environment`) **explicit**; money fields `None` when not published, never `0.0` |
| symbol catalog | `GET /accounts/{id}/symbols` | volume min/step/max, digits, tick size, stops level, suffix handling |
| quote | `GET /accounts/{id}/quote?symbol=` | bid/ask/spread/time; stale is reported, not smoothed |
| candles | `GET /accounts/{id}/candles?symbol=&timeframe=&count=` | provenance and count honesty |
| book | `GET /accounts/{id}/positions`, `/orders` | allow-list filtered; unknown is unknown |
| history | `GET /accounts/{id}/history?days=` | gross profit / swap / commission where the provider has them, `null` where it does not |
| reconcile | `POST /accounts/{id}/reconcile` | account + positions + orders in one answer |
| submit | `POST /accounts/{id}/order` | **never retried**; `client_order_id` idempotent; ambiguous outcome is `ORDER_OUTCOME_UNKNOWN` |
| amend/close/cancel | `POST .../modify`, `/close`, `/cancel` | ticket identity; partial close by volume |
| result | `GET /accounts/{id}/order/{client_order_id}` | the live session's memory, then history; `404` when never seen |
| diagnostics | `GET /livez`, `GET /health` | `/health` **401 without the bearer token** |

Two consequences worth stating plainly:

1. **The app needs no change for phase 1.** `MT5AccountAdapter`,
   `AccountSessionService`, the engine factory and the readiness reports all speak
   this contract. A provider-facing service that implements it is a drop-in
   `MT5_BRIDGE_URL`.
2. **`scripts/verify_mt5_gateway.py` already verifies it** — including the check
   that an order surface refuses anonymous callers.

## 3. Three shapes, one recommendation

| Shape | Where the translation lives | App changes | Risk | Verdict |
| --- | --- | --- | --- | --- |
| **A. Provider-facing bridge** — a second implementation of the HTTP contract above, deployed as its own service; the app points `MT5_BRIDGE_URL` at it | new service, beside `bridge/mt5_bridge/` | none | contained: the money path is untouched, and the same verifier applies | **recommended** |
| **B. In-app provider backend** — a `MT5ProviderBackend` implementing `app/broker/mt5.py:MT5Backend`, or a `MT5GatewayClient`-compatible client | inside the app | new protocol + selection logic in the execution path | highest: provider semantics leak into the money path; every existing gate must be re-proven | rejected for phase 1 |
| **C. Keep the Windows gateway** (exists today) | `bridge/mt5_bridge/` on a cloud Windows VM | none | proven design; needs a Windows instance and an interactive session | keep as the default |

Shape A is chosen because it preserves the property this repository relies on
everywhere: **one place decides, one place refuses**. The adapter refuses; the app
keeps its conjunction, its per-account authorisation and its ledger, unchanged.
It also means the provider can be swapped — or dropped for the Windows gateway —
without touching the application.

Shape B becomes attractive only if a provider offers something the HTTP contract
cannot express (for example a streaming session the app should own). Nothing this
platform does today needs that.

## 4. Custody: what changes, and what must be said out loud

The platform's current guarantee is that **no third party holds an MT5
password**: the gateway holds it in a child process's memory and nowhere else. A
provider necessarily changes that.

| Item | Windows gateway today | Provider |
| --- | --- | --- |
| Where the MT5 password lives | child-process memory; `session-start` body only | the provider's storage (encrypted, under their control) |
| Who can start a terminal session | you, the host operator | the provider's control plane |
| Blast radius of a breach | that host's sessions | the provider's customers, including you |
| Revocation | stop the session, rotate the token | provider token rotation **and** an MT5 password change |

**Decision D1 (required before any code): is provider custody acceptable, and
with which compensating controls?** The plan assumes "yes, with controls": a
dedicated MT5 account per strategy, a scoped API key where the provider supports
scopes, a documented sub-processor list, and a rotation/incident runbook. If the
answer is no, this plan stops here and the Windows gateway remains the only MT5
transport.

`docs/SECURITY_MODEL.md` gains a section either way: "MT5 credentials held by a
sub-processor" is a real change to the threat model, and "a connection test is not
execution authorisation" (Art. 4.3) does not cover it.

## 5. Hard requirements — acceptable only if all of these hold

Each is testable, and each maps to a rule that already exists in code.

| # | Requirement | Enforced by | Proof |
| --- | --- | --- | --- |
| R1 | **Environment is proved, not assumed.** The provider must publish an explicit demo/live classification; a mismatch is refused in **both** directions, and a payload that omits it is refused | `verify_demo_environment` / `verify_live_environment`, `bridge/mt5_bridge/terminal.py:266-362` | contract test where the provider fake lies about the environment |
| R2 | **Live needs two keys.** A live session is refused unless the request claims a recorded authorisation *and* the adapter host sets `MT5_PROVIDER_ALLOW_LIVE=true` (default false) | mirror of `MT5_BRIDGE_ALLOW_LIVE`, `bridge/mt5_bridge/accounts.py:174-182` | claim-without-switch, switch-without-claim, both |
| R3 | **No retry on submit.** A timeout is `ORDER_OUTCOME_UNKNOWN`, never a second order | `app/broker/mt5_gateway.py:307-312` | fake provider that times out after accepting |
| R4 | **Idempotency by `client_order_id`**, answered by `GET .../order/{id}` | the ledger reserves the key before the adapter is called | duplicate-submit test |
| R5 | **Volume and stop validation from provider symbol specs**, never guessed | `bridge/mt5_bridge/terminal.py:51-66` rules | off-step volume, stop inside `stops_level`, wrong-side stop |
| R6 | **Honest history**: gross profit, swap and commission where published, `null` where not; never borrow the balance | Art. 1.8; `app/broker/models.py` | fixture missing `commission` |
| R7 | **Reads do not require order permission**; a read-only credential can quote and read the book | `docs/mt5/SECURITY.md` | read-only key accepted for `/quote` only |
| R8 | **No funding surface at any configuration** | Art. 1.9; `app/safety.py` middleware | route-table assertion: no `deposit`/`withdraw`/`transfer` |
| R9 | **Secrets never leak**: provider token and MT5 password absent from logs, errors, responses; `/health` carries neither | existing redaction tests | log-capture assertions |
| R10 | **Fail closed on provider outage**: sessions `ERROR`, engines `ERROR`, no cached "healthy" | supervisor behaviour today | outage simulation |
| R11 | **The verifier works unchanged**: `scripts/verify_mt5_gateway.py --expect-tls --require-terminal` returns READY against the provider bridge | the script itself | e2e test in CI |
| R12 | **The app is untouched**: the full suite passes with `MT5_BRIDGE_URL` pointing at the provider bridge | `tests/test_mt5_account_adapter.py`, `tests/test_mt5_session_service.py` | contract harness |

R1 is the gate that decides whether this project is viable at all. If the
provider cannot publish a trustworthy demo/live classification, the adapter can
never verify the environment, and Article 4.4 forbids pretending it did.

## 6. Work breakdown

| Phase | Deliverable | Exit criteria | Est. |
| --- | --- | --- | --- |
| **P0 — vendor spike** (no repo code) | a one-page answer per candidate to the question list in §7, paid demo account on the chosen provider | R1 answered in writing with a real payload; a demo order placed and read back by hand; latency measured from Kenya/EU to broker | 1–2 days |
| **P1 — contract fake + harness** | `tests/` harness that serves the §2 contract from a **fake provider** (an in-process HTTP server) and runs the existing adapter suite against it | `tests/test_mt5_account_adapter.py` and `test_mt5_session_service.py` pass against the harness; no app change | 3–5 days |
| **P2 — provider bridge service** | `bridge/mt5_provider/` implementing §2 over the provider's API: sessions, symbols, quotes, candles, book, history, reconcile, order/modify/close/cancel, `/health` | every R in §5 has a test; `scripts/verify_mt5_gateway.py --require-terminal` READY against it in CI | 5–8 days |
| **P3 — demo evidence** | a real demo account trading a full cycle through an engine (open → protect → close), history reconciled, reconciliation clean | `scripts/verify_mt5_account.py` output recorded in `docs/`; Article 4.5 satisfied | 3–5 days |
| **P4 — live enablement** | `MT5_PROVIDER_ALLOW_LIVE` wired into the two-key rule, the runbook, the console copy, the refusal codes | a live session refused six ways (no claim, no switch, wrong env, no authorisation, kill switch engaged, demo provider key) | 2–3 days |

Rough total: **3–4 weeks of one developer's focused time**, of which P0 is the
only part that cannot be done in this repository. Phases are ordered so that
nothing touches money until P4, and P4 is refused by construction until P0–P3 are
done.

**What P1 buys.** The contract harness is the whole risk-reduction play: it proves
the adapter is a drop-in **before** any provider is chosen, and it becomes the
regression suite for a provider swap later. It is also the cheapest phase to
abandon.

## 7. The vendor questionnaire (P0)

Ask each candidate, in writing, and keep the answers:

1. Does the account payload include an **explicit** demo/live/contest
   classification? Show a real demo payload and a real live payload.
2. Can a session be opened for an account whose server/symbol suffix differs from
   another account on the same tenant?
3. What are the order semantics: **netting vs hedging**, partial close, pending
   orders with expiry, and what does the API return when a stop is closer than
   `stops_level`?
4. Is there an idempotency key on order submission, and what does a duplicate
   return? What does a timeout mean — unknown, or refused?
5. Which symbol-spec fields exist (digits, tick size, volume min/step/max, stops
   level, contract size, currency)?
6. History: are gross profit, swap and commission separate fields? Which time
   zone, and is closing-deal detail available?
7. Streaming vs polling for quotes; measured p50/p95 latency to the broker; rate
   limits per second.
8. Credential handling: is the raw MT5 password stored? Encrypted with what? Who
   can decrypt? Is a scoped/limited API key possible? Sub-processors and data
   residency. Breach-notification terms. Deletion on request.
9. Does the control plane expose an action that could **fund** an account? (It
   must not be reachable from our adapter either way — Art. 1.9.)
10. SLA, status page history, and what the API returns during maintenance
    (fail closed, or a cached "healthy"?).
11. Price at 1 account / 4 accounts, and the cost of a second region.

Refuse a vendor that answers (1) or (4) vaguely. Those two are the adapter's
foundation.

## 8. Decisions required before implementation

| # | Decision | Options | Recommended | Blocks |
| --- | --- | --- | --- | --- |
| D1 | Is third-party custody of the MT5 password acceptable? | yes with controls / no | yes with controls **or stop** | everything |
| D2 | Shape | provider bridge (A) / in-app backend (B) | A | P1 |
| D3 | Mixed fleets: can one account use the Windows gateway while another uses the provider? | no (one `MT5_BRIDGE_URL`) / yes (per-connection `gateway_url`, already a column but unused) | **no for v1**; note the cost | P2 |
| D4 | Provider region and data residency | same region as the broker / nearest to the app | nearest the **broker** (latency is execution quality) | P0 |
| D5 | What the platform says about custody in the console | silent / explicit disclosure on the MT5 panel and in `/api/mt5/status` | **explicit** — Article 4 in both directions | P4 |
| D6 | If the provider is down, do engines retry or stop? | retry with backoff / stop and mark `ERROR` | stop and mark `ERROR` (today's behaviour) | P2 |

D3 matters more than it looks: `broker_connections.gateway_url` exists and is
stored, but `MT5AccountAdapter` always builds its client from the deployment-wide
`MT5_BRIDGE_URL`. Supporting mixed fleets means threading a per-account URL
through the factory — a change in the money path, which is why it is a separate
decision rather than a phase.

## 9. Risks and kill criteria

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Provider cannot prove demo vs live (R1) | medium | fatal | P0 answers it before any code; kill the project if it cannot |
| Provider silently retries or duplicates an order | medium | severe | R3/R4 tests; refuse a vendor without an idempotency key |
| Symbol/stop semantics differ enough to reject valid orders | high | moderate | R5 against the provider's own specs; start with one symbol |
| Latency makes the strategy worse than the gateway | medium | moderate | measure in P0; it is a strategy decision, not a code one |
| Provider outage during an open position | certain over a year | moderate | positions live at the **broker**, not the provider; recovery is reconciliation at startup (already implemented) |
| Credential breach at the provider | low | severe | D1 controls: dedicated account, scoped key, rotation runbook |
| Provider changes API without notice | medium | moderate | pin a version; the contract harness is the alarm |
| Cost creep (per-account pricing) | medium | low | price question in P0; the Windows gateway stays a fallback |

**Kill criteria** — stop and keep the Windows gateway if any of these is true
after P0/P1: no explicit environment classification; no idempotency key; no
symbol specifications; the API's only realistic use requires storing credentials
we cannot scope; or P1 cannot pass the existing adapter suite without changing the
application.

## 10. Out of scope

* Funding, deposits, withdrawals, transfers — Article 1.9, permanently.
* Provider-hosted strategy, signals or risk — the provider is a terminal.
* Multi-provider failover or load balancing.
* Per-account transport selection (D3) in v1.
* Migrating cTrader to anything — it needs no Windows host.
* A second implementation for MT4.

## 11. What "done" looks like

1. `scripts/verify_mt5_gateway.py --expect-tls --require-terminal` returns READY
   against the provider bridge, from this host.
2. `pytest tests` passes unchanged, with `MT5_BRIDGE_URL` pointing at it.
3. A demo account has traded a full cycle through an engine and reconciled clean,
   with the evidence recorded in `docs/`.
4. A live session is refused in the six ways listed in P4 unless every key is
   turned deliberately.
5. `docs/SECURITY_MODEL.md` names the sub-processor, the controls and the rotation
   procedure.

Until (1)–(5) are true, this document is a plan and the platform's MT5 transport
remains the Windows gateway — which is deployed, provisioned and verified today.
