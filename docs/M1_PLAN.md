# M1 — Multi-account and configuration foundation

**Goal.** Make accounts data, make configuration scoped and reversible, make
credentials encrypted, and prove demo/live isolation in tests — without
breaking a single existing behaviour.

**Non-goals for M1.** Broker sessions per account (M2/M3), engine supervision
(M4), advanced risk (M5), the full Command Center (M6), production rollout (M7).

---

## Task list

| # | Task | Deliverable |
| --- | --- | --- |
| 1 | Repository audit | `docs/ARCHITECTURE_AUDIT.md` |
| 2 | Architecture documentation + constitution | `docs/WHITEPAPER.md`, `docs/CONSTITUTION.md` |
| 3 | Credential encryption | `app/credentials/cipher.py` |
| 4 | Settings for the encryption key | `app/config.py`, `.env.example` |
| 5 | Database architecture | `app/db/models.py` (+6 tables) |
| 6 | PostgreSQL-compatible migration | `migrations/versions/0010_multi_account_foundation.py` |
| 7 | Broker-connection service | `app/accounts/service.py` |
| 8 | Account CRUD with owner scope + demo/live isolation | `app/accounts/service.py` |
| 9 | Write-only credential storage and rotation | `app/accounts/service.py` |
| 10 | Per-account live authorisation workflow (request/revoke, audited) | `app/accounts/service.py` |
| 11 | Engine registration foundation | `app/accounts/service.py` |
| 12 | Scoped configuration registry (inheritance, preview, versions, rollback) | `app/config_registry/service.py` |
| 13 | Account APIs | `app/api/routes_accounts.py` |
| 14 | Broker-connection APIs | `app/api/routes_connections.py` |
| 15 | Configuration APIs | `app/api/routes_config_registry.py` |
| 16 | Configuration Centre frontend | `frontend/src/pages/settings/ConfigRegistryPanel.jsx` |
| 17 | Account registry frontend | `frontend/src/pages/settings/AccountRegistryPanel.jsx` |
| 18 | Tests | `tests/test_credentials.py`, `tests/test_accounts.py`, `tests/test_config_registry.py`, `tests/test_migrations.py` |
| 19 | PostgreSQL verification | `scripts/verify_postgres.py` |
| 20 | Documentation update + security note | `docs/`, `README.md` |

---

## Acceptance criteria

1. **Many accounts, no code change.** `POST /api/accounts` creates an account
   with a UUID; `GET /api/accounts` lists it. Duplicate names in one owner
   scope are refused with `409`.
2. **Demo/live isolation.** A live account cannot be created with
   `execution_mode=demo`; a demo account cannot hold a live authorisation;
   environment is part of the broker-connection identity.
3. **Credentials are encrypted.** The database column contains no plaintext;
   the API never returns a value, only `fields` names, a `****abcd` hint and a
   timestamp. Writing without a configured key fails closed with a machine
   code, not a silent success.
4. **Ownership.** A lookup from another owner scope returns `404`, never a
   partial row.
5. **Live authorisation is locked by default.** The request is recorded
   (`requested`, actor, timestamp) and activation is refused because
   `LIVE_TRADING_ENABLED` is false. Revocation is always allowed.
6. **Configuration precedence.** global → broker → account → engine →
   strategy, field by field, with provenance returned for every field.
7. **Validation.** An invalid value at any scope is refused with field-level
   errors and nothing is written.
8. **Versioning and rollback.** Every write appends a revision; rollback writes
   a new revision with the old values and never rewrites history.
9. **Global scope stays single-sourced.** A `global` write goes through
   `runtime.update_section`, so `/api/settings` and the registry cannot disagree.
10. **Migrations.** `alembic upgrade head` succeeds on SQLite and PostgreSQL;
    the new tables exist with their constraints.
11. **No regression.** The existing suite still passes (653 baseline).
12. **No dead UI.** Each new control calls a working endpoint; anything not yet
    implemented (per-account live verification) says so explicitly.

---

## Verification commands

```bash
# unit / regression suite
.venv/bin/python -m pytest -q

# migrations on the development database
.venv/bin/alembic upgrade head
.venv/bin/alembic current

# PostgreSQL proof (creates and drops a scratch database)
.venv/bin/python scripts/verify_postgres.py

# console build
cd frontend && npm run build
```

---

## Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Two sources of truth for settings | `global` registry writes delegate to the runtime settings service (D3) |
| Partial config producing an invalid document | Validation always runs on the *resolved* document, not the patch |
| Credential key lost → accounts unusable | Key rotation support via `_PREVIOUS`; documented in `.env.example`; tests cover decrypt with the old key |
| Live workflow read as "live trading works" | The API returns `activation_refused` with the deployment reason; the UI states the same |
| New routes slipping past the safety middleware | Names avoid `orders/execute/execution/live/funding`; a test asserts the forbidden-path guard still fires |

---

## Status

Implemented in this increment — see the "M1 completion record" section appended
below once the suite is green.

---

## M1 completion record

**Date:** 2026-12-04 · **Baseline commit:** `3d2e39b` · **Migration head:** `0010`

### Delivered

| Area | Implementation |
| --- | --- |
| Encryption | `app/credentials/cipher.py` — Fernet, rotation via `_PREVIOUS`, fail-closed without a key, `mgc1:` envelope, flat bounded payloads |
| Settings | `CREDENTIAL_ENCRYPTION_KEY`, `_PREVIOUS`, `OWNER_SCOPE`; key format validated at boot; staging/production require it |
| Schema | `broker_connections`, `trading_accounts`, `account_credentials`, `trading_engine_records`, `configuration_entries`, `configuration_revisions` |
| Migration | `0010_multi_account_foundation` — verified on SQLite and generated for PostgreSQL (offline DDL) |
| Accounts | `app/accounts/service.py` — create/read/update/retire, owner scope, immutable identity, environment-bound execution modes, audited via `settings_audit` |
| Credentials | Write-only storage, per-broker field allow-list, live acknowledgement, decrypt for engines only |
| Verification | Honest: checks presence + decryptability, reports `ACCOUNT_SCOPED_SESSION_NOT_IMPLEMENTED` and no balance |
| Live authorisation | Request/record/revoke with actor + timestamp; activation refused by deployment |
| Engines | Idempotent registration, unique per account, `STOPPED` state, retirement blocked while active |
| Configuration | `app/config_registry/service.py` — five scopes, inheritance, provenance, preview, validation of the resolved document, revisions, rollback, global delegation |
| APIs | `/api/accounts`, `/api/broker-connections`, `/api/config` (17 paths, none matching the forbidden-path guard) |
| Console | Settings → *Account registry* and *Configuration centre* (create, credentials, verification, authorisation, engine, scope editor, preview, history, rollback) |
| Tests | `test_credentials.py` (11), `test_accounts.py` (28), `test_config_registry.py` (17), `test_migrations.py` (4) |
| Tooling | `scripts/verify_postgres.py` (scratch database, exit 2 when no PostgreSQL URL) |

### Verification evidence

```
$ .venv/bin/python -m pytest
713 passed

$ DATABASE_URL=sqlite:////tmp/mig_test.db alembic upgrade head
... 0009 -> 0010, multi-account and configuration foundation

$ DATABASE_URL='postgresql+psycopg://u:p@localhost:5432/mtaagrid' \
    alembic upgrade 0009:0010 --sql
CREATE TABLE broker_connections (...);   # PostgreSQL dialect renders cleanly

$ python scripts/verify_postgres.py
verify_postgres: no PostgreSQL URL configured ... (exit 2 — honest, not a pass)

$ cd frontend && npm run build
✓ built successfully
```

### Known limitations (deliberate, documented)

1. A per-account broker session does not exist yet (M2 cTrader, M3 MT5).
   Verification therefore never reports an account as *verified*.
2 Redis is still unused; the scheduler and rate limiter remain process-local.
3. Users/roles do not exist; `owner_scope` is the isolation boundary and the
   audit actor is coarse (`api-key` / `local-operator`).
4. PostgreSQL was verified by dialect-rendered DDL plus a ready-to-run script;
   this workstation has no PostgreSQL credentials, so the online run is left
   for the operator (`scripts/verify_postgres.py`).
5. The `global` registry layer mirrors revisions but its authoritative store
   remains `app_settings` (by design, decision D3).

### Security review note

* Credentials are encrypted with an authenticated cipher; the key is environment
  only; ciphertext is never selected into a response.
* Endpoints are write-only for secrets and return field names plus a 4-character
  hint; `no-store` on `/api` is unchanged.
* New paths avoid `orders|execute|execution|live|funding`; a test asserts the
  guard still matches nothing.
* Live activation remains impossible in this build; the workflow records intent
  and refuses capability, in the UI as well as the API.
* Account retirement destroys the encrypted blob and leaves broker positions
  untouched, so a registry delete can never be mistaken for flattening a book.
