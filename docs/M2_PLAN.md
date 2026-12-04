# M2 — Complete cTrader integration (per account)

**Goal.** Turn the cTrader integration from "one credential set in `.env`" into
"any number of registered accounts, each with its own OAuth tokens, its own
session, its own environment and its own observed snapshot" — without weakening
a single execution gate.

**Non-goals.** MT5 per-account sessions (M3), engine orchestration (M4), live
account activation (locked in this build), order routing from a browser click.

---

## Delivered

| Area | Implementation |
| --- | --- |
| OAuth 2.0 | `app/broker/ctrader_oauth.py` — documented authorisation URL, token endpoint, code exchange, single-use refresh, expiry handling, secret-free errors |
| Token storage | Tokens are merged into the account's encrypted blob (`access_token`, `refresh_token`, `token_type`, `expires_at`), preserving the client identity |
| Token refresh | `AccountService.refresh_access_token` + automatic refresh inside a session before it expires |
| Per-account session | `app/broker/ctrader_session.py` — own credentials, host derived from the environment, read-only payload allow-list (11 types, no order message) |
| Account discovery | `ProtoOAGetAccountsByAccessTokenReq` 2149 / 2150 (documented numbering) |
| Account information | trader 2121, assets 2112, symbols 2114, symbol detail 2116 |
| Market data | historical trendbars 2137 through the *account's* session, labelled `ctrader`, never synthetic |
| Positions and orders | reconcile 2124, normalised to symbols, lots, protection state |
| Realised history | deal list 2133 with the documented 7-day window |
| Equity honesty | `balance + netUnrealizedPnL` only when every open position reports; otherwise `None` |
| Reconciliation | broker positions versus tracked ids, with the ledger scope stated |
| Verification | `app/accounts/verification.py` — real snapshot on success; `locked`/`unsupported`/`failed` otherwise |
| Per-account execution | `app/broker/ctrader_account_execution.py` — Settings overlay carrying the account identity; every existing gate (layer, approval, demo-only) still applies |
| Snapshot persistence | migration `0011`: `last_balance`, `last_equity`, `last_margin_used`, `last_snapshot_at`, `last_snapshot_note` + `account_id` on ledger tables |
| APIs | `/api/ctrader/oauth/*`, `/api/accounts/{id}/{snapshot,discovery,symbols,candles,positions,deals,reconciliation}` |
| Console | Account registry → *Broker session*: OAuth link, code exchange, token refresh, snapshot, symbols, discovery, reconciliation |
| Token revocation recovery | a `ProtoOAAccountsTokenInvalidatedEvent` (2147) refreshes once and retries the read; without a refresh token it reports `REFRESH_TOKEN_MISSING` |
| Session diagnostics | `GET /api/accounts/{id}/session` — host, auth state, request count, allow-list, `order_capable: false` |
| Execution readiness | `GET /api/accounts/{id}/readiness` — every gate named (environment, credentials, layer, orders-scope approval, API approval, symbol map); sends nothing |
| Operator evidence | `scripts/verify_ctrader_account.py` — verifies one registered demo account read-only, prints a masked snapshot, exits 0/1/2 |
| Tests | `test_ctrader_oauth.py` (13), `test_ctrader_session.py` (22), `test_account_verification.py` (10), `test_ctrader_account_execution.py` (12), `test_ctrader_oauth_api.py` (9), `test_db_bootstrap.py` (+1) |

---

## Acceptance criteria and evidence

| # | Criterion | Evidence |
| --- | --- | --- |
| 1 | OAuth URL and token calls match Spotware's documentation | `test_authorisation_url_carries_the_documented_parameters`, `test_exchange_code_uses_the_documented_grant_and_parses_tokens`; payload numbers taken from `ProtoOAPayloadType` in Spotware's published protobuf |
| 2 | Tokens are never returned or logged | `test_manual_exchange_stores_tokens_without_returning_them`, `test_transport_failure_does_not_leak_the_secret_or_code`, `test_health_never_contains_a_token` |
| 3 | A session authenticates as *its* account | `test_the_session_authenticates_the_account_not_the_deployment` (deployment token absent from every frame) |
| 4 | Demo/live separation is structural | host from `host_for_environment`, live refused with `LIVE_ACCOUNT_LOCKED` before any connection |
| 5 | No order can leave the read session | allow-list test: 2106/2110/2111/2108 refused before a frame is built |
| 6 | Unknown is not zero | unreported P&L → equity `None`; `margin_free` always `None` (not published) |
| 7 | Verification reflects reality | success persists balance/equity/leverage + capture time; failure keeps `verification_pending` and the code |
| 8 | Per-account execution keeps every gate | disabled layer / unapproved app still refused; live account refused |
| 9 | Migrations still run everywhere | `tests/test_migrations.py` asserts head `0011` and the new columns on SQLite; PostgreSQL DDL renders |
| 10 | No regression | full suite: **780 passed** |

### Verification commands

```bash
.venv/bin/python -m pytest                    # 780 passed
.venv/bin/alembic upgrade head                # 0009 -> 0010 -> 0011
DATABASE_URL='postgresql+psycopg://u:p@host/db' \
  .venv/bin/alembic upgrade 0009:0011 --sql    # PostgreSQL DDL renders
cd frontend && npm run build                  # ✓ built
```

### Proving it against a real demo account (operator step)

```bash
python scripts/verify_ctrader_account.py --list
python scripts/verify_ctrader_account.py --account <uuid> --symbols
python scripts/verify_ctrader_account.py --account <uuid> --json
```

The script opens that account's own session, prints a masked snapshot and the
broker's symbol specifications, and records the snapshot on the account.  It
never sends an order and never prints a token.  Exit code 0 means the broker
answered for that account; 1 means it refused; 2 means the broker has no
per-account session in this build.

---

## What M2 does **not** prove

* **No real broker session was opened while building this.** The tests use a
  scripted proxy; the code paths, frames and parsers are exercised, but a live
  demo handshake still needs the operator's application credentials. Use
  `scripts/verify_ctrader.py` / `scripts/ctrader_demo_verify.py` and then the
  console's *Authorisation link* → *Exchange code* → *Snapshot* flow against a
  demo account, and record the result here before claiming it end to end.
* Live accounts remain locked (`LIVE_TRADING_ENABLED` is a refused value), so a
  verified live snapshot is not available in this build.
* MT5 verification reports `ACCOUNT_SCOPED_SESSION_NOT_IMPLEMENTED` (M3).
* Order submission stays on the existing, separately approved demo path; M2 adds
  no HTTP order route and the read session cannot produce one.

---

## Evidence — real demo contact (recorded 2026-12-04)

The gap this plan left open — "a live demo handshake still needs the operator's
application credentials" — is now closed. Both halves were run against
`demo.ctraderapi.com` with the account's own encrypted credential blob.

`python scripts/verify_ctrader.py` (process-level, read-only transport):

```
gates  provider=ctrader transport=websocket:5036 demo_only=True approved=True
health name=ctrader simulated=False token_valid=True
data   EURUSD H1: rows=20 source=ctrader is_synthetic=False coverage=100.0%
       range 2026-12-03T22:00:00Z -> 2026-12-04T17:00:00Z
ALL CHECKS PASSED (read-only: no order was sent or could be sent)
```

`python scripts/verify_ctrader_account.py --account <uuid> --symbols`
(account-scoped session, from the encrypted store):

```
status    verified  code=VERIFIED
masked    ****6696
money     balance=997.86 equity=997.86 (balance (no open position))
book      positions=0 pending=0 symbols=1004 captured=2026-12-04T18:13:22Z
symbol    EURUSD: id=1 digits=5 lot=10000000
symbol    GBPUSD: id=2 digits=5 lot=10000000
No order was sent. This script only authenticates and reads.
```

What this **retires**: the JSON-over-WebSocket-on-5036 assumption (it was a
MEDIUM risk in the audit and it is correct), application auth (2100), account
auth (2102), token validity, discovery (1,004 symbols), real instrument specs
(digits and contract size), the money contract (`balance`/`equity` published,
`used`/`free` absent and therefore reported as *not published*, not zero), and
the account's own credential decryption path.

What it does **not** prove: order submission, deal history reconciliation, or a
running engine. `execution_mode` for this account is `demo`, so starting the
engine submits real demo orders — that stays an operator decision, and the
engine record is left `STOPPED` with `desired_state=None`, which is also the
proof that a restart cannot re-arm it.

### Defect found and fixed while obtaining this evidence

Storing the credentials failed with `FOREIGN KEY constraint failed`.
`app/db/bootstrap.py` quarantines an incompatible legacy table by renaming it to
`<table>_legacy_v0`, and both SQLite (≥ 3.25) and PostgreSQL **rewrite other
tables' foreign keys to follow a rename**. After the first boot on an upgraded
database, `account_credentials` and `trading_engine_records` therefore pointed
at `trading_accounts_legacy_v0`, so credentials could not be stored and an
engine could not be registered — on any database that had ever been upgraded,
while a fresh test database stayed green and hid it.

`repair_dangling_foreign_keys()` now runs on every boot: it rebuilds a child
table whose foreign key still targets a `*_legacy_v0` table, preserves every
row, recreates the table's indexes, reports how many rows have no parent in the
live table (it never deletes them), and returns nothing when the schema is
healthy. `tests/test_db_bootstrap.py::
test_a_quarantined_parent_does_not_leave_children_pointing_at_the_copy`
reproduces the failure and pins the repair. The local database was backed up
(`scripts/backup_db.sh`) and repaired in place: `integrity_check ok`,
`foreign_key_check` clean.

---

* Tokens and client secrets live only in the encrypted credential blob; OAuth
  responses are reduced to `{present, token_type, expires_at}` before leaving
  the server.
* The authorisation flow binds a short-lived `state` to the account it was
  started for, and a manual exchange exists so a restart is not a dead end.
* Live credential writes still require the explicit risk acknowledgement.
* New routes avoid `orders|execute|execution|live|funding`; the existing test
  that scans the OpenAPI document for those segments still passes.
* The per-account execution adapter copies the process settings rather than
  mutating them, so two accounts cannot leak credentials into each other.
