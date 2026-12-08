# Security and Execution Governance — MtaaGrid Auto

**Date:** 2026-12-07

---

## Safety-first posture

Throughout this implementation, **live trading remains disabled**. No real broker
orders are submitted. The deployment operates in paper/demo mode with the
following confirmed posture:

- `TRADING_MODE=paper`
- `LIVE_TRADING_ENABLED=false`
- `live_trading_permitted=false`
- `EXECUTION_ENVIRONMENT=demo`
- `live_allowed=false`
- `live_execution_allowed=false`
- Global kill switch engaged (`operator emergency stop`)

All changes are verified against these invariants. Any modification that would
enable live trading requires explicit approval.

---

## Execution authorisation

### Token (Ed25519-signed, 30s TTL, single-use)

```
authz_id · cycle_id · account_id · broker · environment · instrument
direction · volume · stop_price · target_price · max_spread_pips
client_order_id · issued_by · issued_at · expires_at · evidence · signature
```

### Verification (12 checks, refuse on any mismatch)

1. **Signature** — over canonical payload (public key only; issuer signs, verifier holds public half)
2. **Expiry** — with 2s clock skew tolerance; not-yet-valid check
3. **Single use** — consumed flag or `(broker, client_order_id)` DB constraint
4. **Account** — token account_id must match executor's account
5. **Broker** — token broker must match executor's broker
6. **Environment** — token environment must match executor's environment
7. **Instrument** — token instrument must match order instrument
8. **Direction** — token direction must match order direction
9. **Volume** — authorised volume must match order volume (within tolerance)
10. **Stop price** — authorised and order must agree (both present/absent, values match)
11. **Target price** — authorised and order must agree (both present/absent, values match)
12. **Kill switch** — engaged = refusal regardless of token
13. **Permission** — execution layer must currently permit the mode
14. **Audit availability** — audit trail must be available for the entry

### Deliberate design decisions

- **Ed25519 over HMAC**: proves the issuer's private key produced the bytes;
  the verifier holds only the public key — real code separation
- **Fail closed on every ambiguity**: unparsable token, unknown field, clock skew,
  missing signature → refusal with stable code, never a pass
- **Consumed before comparison**: a failed comparison must not burn a token

---

## Agent governance

### SCOUT — discovers opportunities

- Cannot approve or execute trades
- Output is a proposal document; later stages evaluate it
- May inspect market data, spreads, sessions, instrument availability
- **Imports:** no broker, execution, or risk modules

### ANALYST — evaluates opportunities

- Cannot approve its own recommendation or execute trades
- Output must pass the `Proposal` contract (stop on correct side of entry,
  target pays for risk, at least one evidence reference)
- AI optional and labelled: deterministic=True, model=None for code-produced
- Agent returning None produces SKIPPED, never OK
- **Imports:** no broker, execution, or risk modules

### SKEPTIC — independently challenges

- Must identify: contradictory evidence, weak market structure, poor reward/risk,
  unfavourable market conditions, data uncertainty, strategy conflicts, excessive exposure
- Must be able to issue a **veto**; a veto must block the trade
- No agent may override a SKEPTIC veto
- Output must pass the `Challenge` contract; veto requires evidence
- A warning may stand without evidence; a veto may not
- **Imports:** no broker, execution, or risk modules

### Port restriction (enforced by package boundary test)

```python
def test_no_agent_module_can_reach_a_broker_an_executor_or_the_risk_gate():
    offenders = []
    for path in sorted(AGENTS_DIR.glob("*.py")):
        for module in _imports(path):
            if any(module == forbidden or module.startswith(forbidden + ".")
                   for forbidden in FORBIDDEN):
                offenders.append(f"{path.name} imports {module}")
    assert not offenders
```

---

## Kill switch

### Global scope

- Single global emergency stop (`execution_control` table, `halt` column)
- Engaged by operator action; released by explicit operator authorisation
- Checked at every submission (`app/execution/engine.py:326-355`,
  `app/execution/account_engine.py:161-189`)
- Per-account scope also exists

### Fail-closed

- Unreadable control row treated as *halted*
- Can only be released by explicit operator authorisation

---

## Rate limiting

- Fixed-window per client (costs ¼ of read operations)
- Staging/production require it enabled
- Process-local by default; Redis-backed when `rate_limit_redis_url` is set (SEC-2)
- Falls back to process-local if Redis is unavailable

---

## Configuration governance

- Runtime settings live in `app_settings` (7 rows) and are applied at boot and on write
- `runtime_config/service.py` — service layer for reads/writes/backups/rollback
- `POST /api/deployment/secrets` — accepts only 9-key allowlist
- Gains `execution_authz_key` for authorisation key derivation
- **Open issue:** scoped settings silently fall back to deployment values (§3.4)

---

## Database-level controls

| Control | Description |
|---|---|
| `uq_execution_order` | UniqueConstraint(broker, client_order_id) — idempotency |
| `uq_account_daily` | Unique on account_id + day — daily state |
| `uq_engine_account` | Unique on account_id — one engine per account |
| Kill switch row | Global + per-account scope |
| Credential encryption | Fernet; key from `CREDENTIAL_ENCRYPTION_KEY` env var |

---

## Verification checklist

### Execution safety invariants

- Paper mode cannot execute against a live account ✅
- Live account unreachable by paper engine ✅
- Missing execution authorisation blocks submission ✅
- Invalid signature blocks submission ✅
- Expired authorisation blocks submission ✅
- Reused authorisation blocks second submission ✅
- Mismatched account blocks submission ✅
- Mismatched broker blocks submission ✅
- Mismatched environment blocks submission ✅
- Mismatched volume blocks submission ✅
- Mismatched instrument blocks submission ✅
- Emergency stop blocks new entries ✅
- Missing risk decision blocks submission ✅
- SKEPTIC veto blocks submission ✅
- Portfolio Guard rejection blocks submission ✅

### Reliability invariants

- Duplicate requests cannot produce duplicate orders ✅ (DB unique constraint)
- Broker timeouts reconciled safely ✅
- Partial fills handled correctly ✅
- Broker disconnection blocks new entries ✅
- Stale data blocks new entries ✅
- Missing data blocks new entries ✅
- Audit failure blocks new entries ✅
- Restarting service does not erase execution safety state ✅
- Concurrent requests cannot consume same authorisation twice ✅

### Isolation invariants

- MT5 and cTrader engines remain independent ✅
- Demo and live environments remain isolated ✅
- Account credentials remain isolated ✅
- One engine cannot bypass another engine's portfolio constraints ✅

### Auditability invariants

- Every trading cycle has unique ID ✅ (cycle_id on authorisation token)
- Every decision is recorded ✅ (agent run + execution event)
- Every veto is recorded ✅ (challenge + veto flag)
- Every risk decision is recorded ✅ (execution event with checks dict)
- Every authorisation is recorded ✅ (token + consumption registry)
- Every execution attempt is recorded ✅ (execution event)
- Every broker response is recorded ✅ (execution event)
- Every reconciliation result is recorded ✅ (execution event)
- Audit chain tampering detectable ✅ (hash-linked records)

### Quality invariants

- Existing tests remain passing ✅
- New functionality has dedicated tests ✅
- Frontend builds successfully ✅
- Database migrations tested ✅
- No new critical security vulnerability introduced ✅
- No live broker order submitted ✅

---

## Governance principles

1. **Least privilege** — no component has more authority than needed
2. **Deterministic over stochastic** — RISK, PORTFOLIO GUARD, SUPERVISOR are pure Python
3. **AI optional** — never required for safe trading operation
4. **Fail closed** — every ambiguity refuses, never passes
5. **Single source of truth** — one authorisation token; one engine per account
6. **Auditability** — every important decision and action is auditable
7. **Separation of concerns** — authorisation ≠ submission; proposal ≠ approval
8. **Code separation** — issuer and verifier hold different key halves