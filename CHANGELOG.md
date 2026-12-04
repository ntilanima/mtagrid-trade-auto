# Changelog

Newest first. The project records what was **verified**, not what was attempted;
where something is unproven it says so.

---

## [Unreleased] — authentication (M1a)

### Added
- `app/auth/` — users, devices and refresh-token lineages, with **no new
dependency**: scrypt password hashing and HS256 JWTs are stdlib-only.
- `users`, `device_registrations`, `auth_sessions` (migration `0014`, additive).
- `/api/auth/{login,refresh,logout,me,devices,users}` (7 paths).
- Roles `viewer`/`operator`/`admin`: a viewer may read but a write answers
  `403 ROLE_REQUIRED`; a role change invalidates an existing token immediately.
- Refresh rotation with replay detection: reusing a rotated token revokes the
  whole lineage. Revoking a device kills its sessions in the same transaction and
  a revoked fingerprint cannot re-register.
- `scripts/create_user.py` (no default credentials anywhere), `docs/AUTH.md`.
- Tests: 44 new (12 primitives, 16 service, 16 HTTP), suite 1,094 → 1,138.

### Decisions
- Users are **off by default** and refuse to boot when enabled without
  `AUTH_JWT_SECRET` or without `API_AUTH_ENABLED`. The API key keeps machine
  authority, so nothing that worked before needs changing.
- JWT `alg` is never read from the token, `exp` is mandatory, and `iat` may not be
  in the future: the three classic JWT bypasses are refusals, not warnings.

### Fixed while building it
- SQLite returns naive datetimes for `DateTime(timezone=True)` columns while
  PostgreSQL returns aware ones, so comparing a stored timestamp with ``now``
  raised on SQLite only. All stored timestamps are now normalised to UTC before
  comparison.

---

## [Unreleased] — deployment readiness (M3a)

### Added
- `scripts/audit_host.sh` — read-only host audit (human, `--json`, `--priority`).
  Installs nothing, starts nothing, writes nothing outside `/tmp`; a test asserts
  it contains no destructive command.
- `deploy/nginx/auto.mtaagrid.com.conf` — separate site for the new hostname,
  TLS, rate limiting, `/docs` 404, proxy to `127.0.0.1:8010`.
- `.env.production.example` — fail-safe production template: auth on, paper mode,
  every broker path off, no real secret.
- `tests/test_deployment_isolation.py` (12 tests) — encodes the rule that this
  deployment cannot disturb the MtaaGrid production stack.
- Docs: `DEPLOYMENT.md`, `API_DOCUMENTATION.md`, `MOBILE_APP.md`, this file.

### Changed
- `docker-compose.prod.yml` is now unambiguously its own project: `name:
  forex-autobot`, volume `forex_pg` (was `mtaagrid_pg`), network
  `forex-internal`, database/user default `forex` (was `mtaagrid`), API bound to
  `127.0.0.1:8010` (was `:8000`), memory limits on both services, database still
  unpublished.

### Verified
- Full suite green; frontend builds; preflight 7 ok / 3 warn / 0 fail.

---

## [8386756] — MT5 connector (fail-closed demo sessions)

### Added
- `app/broker/mt5_connection.py` — nine connection states, `DEMO_VERIFIED`
  distinct from `CONNECTED`, exponential backoff (2→60 s), a heartbeat that
  demotes a link which stops proving it is demo, bounded transition trail, masked
  logins.
- `app/api/routes_mt5.py` — 11 read/session routes. **No order route**, by
  design: the safety middleware refuses order-shaped paths and a test asserts it.
- Settings: `MT5_ENABLED` (default false), `MT5_ENVIRONMENT` (default `unset`),
  `MT5_LIVE_TRADING_ENABLED` (must stay false; refuses to boot otherwise),
  connection timeout, reconnect, heartbeat interval — all validated.
- `scripts/verify_mt5_account.py`, `Mt5Panel` in the console, 6 MT5 notification
  events, `docs/mt5/*` (6 documents).
- Tests: 60 new (24 connection, 15 API, 14 config, 7 wiring), 1,082 total.

### Fixed
- **Fail-open environment check**: `MT5AccountAdapter._account_from` accepted a
  gateway payload that omitted `is_demo`, treating it as demo. It now uses the
  same fail-closed verification as the connector. All 66 existing MT5 tests still
  pass, which is the evidence that the bridge always reported the flag.

---

## [d8a7f3b] — schema repair + first real broker evidence

### Fixed
- **Production-blocking**: a schema quarantine renames an incompatible table to
  `<table>_legacy_v0`, and SQLite (≥ 3.25) and PostgreSQL rewrite *other* tables'
  foreign keys to follow the rename. On any upgraded database,
  `account_credentials` and `trading_engine_records` pointed at
  `trading_accounts_legacy_v0`, so storing a credential or registering an engine
  failed with `FOREIGN KEY constraint failed` — while a fresh test database never
  showed it. `repair_dangling_foreign_keys()` now rebuilds affected children on
  every boot, preserving rows, recreating indexes and reporting orphans rather
  than deleting them. The local database was backed up and repaired in place.

### Verified
- First real broker contact: 20 EURUSD H1 bars with `is_synthetic=False`; the
  account snapshot returned `VERIFIED`, balance/equity 997.86, 1,004 symbols,
  EURUSD id=1 / 5 digits / 100,000 contract. No order was sent.

---

## [b8dd30d] — M6 + M7: command centre and production deployment

### Added
- Trading Command Centre built from durable records only
  (`source.broker_io=false`): engines, orders, activity, realised performance with
  unknowns excluded.
- Notification events wired into the supervisor and the per-account engine.
- Process-per-engine (`ENGINE_RUNNER=process`), `/api/deployment/readiness`,
  `scripts/{preflight,drill_recovery,verify_authorisation,soak_demo}.py`, systemd
  units, production Compose.
- Tests: 991 → 1,021.

### Fixed
- A worker's broker session leaked when its loop ended by failure or policy; the
  `finally` is now idempotent and drops the worker so a resume reconnects.

---

## [3afc0e2] — M5: risk and execution from broker facts

### Added
- Broker-grid sizing (contract size, volume step, pip value), notional exposure
  caps (gross/symbol/currency), durable per-account trading day, seven protective
  policies, account-scoped halt and release.

---

## [8de514c] / [0cd7fd9] — M4: independent supervised engines

### Added
- Durable seven-state engine machine, one worker per account, start/pause/resume/
  stop/restart/reconcile/emergency-stop, per-account risk context, idempotent
  submission with a deterministic `client_order_id`.

---

## [4d170c0] — M3: multi-account MT5 Windows gateway

### Added
- `bridge/mt5_bridge/`: FastAPI service, one terminal process per account,
  `LiveAccountRefused`, bearer token compared with `hmac.compare_digest`, optional
  TLS, 30+ routes; Linux-side `MT5GatewayClient` and per-account adapter.

---

## [a7179a5] / [a5e6da4] — M2: cTrader per account

### Added
- OAuth 2.0 with refresh, read-only sessions with an 11-type allow-list,
  discovery, symbols, trendbars, positions, deals, reconciliation, honest equity
  (unpublished values are `null`, never zero), live-host refusal.

---

## [52006fc] — M1: multi-account foundation

### Added
- Six tables, Fernet credential encryption with rotation, account CRUD with
  `owner_scope` isolation, live-authorisation request/revoke, scoped configuration
  registry (5 scopes, preview, revisions, rollback), console panels.

---

## Known limitations (carried forward, not regressions)

* No real MT5 terminal has been connected; no demo order has been sent to any
  broker.
* The PostgreSQL migration chain has never executed online.
* No user model, devices, sessions or RBAC: one shared API key.
* No Android app, no PWA manifest, no push channel.
* One strategy exists (`ema_trend_rsi_adx`); the registry and the other nine
  candidates are not built.
