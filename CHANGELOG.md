# Changelog

Newest first. The project records what was **verified**, not what was attempted;
where something is unproven it says so.

---

## [Unreleased] — backtest sweeps and walk-forward are registry-driven

### Fixed
- **`app/backtest/sweep.py` could only ever evaluate one strategy.** `SUPPORTED_STRATEGIES`
  was the one-element tuple `("ema_trend_rsi_adx",)`, `SWEEPABLE_PARAMS` and `DEFAULT_GRID`
  were hard-coded literals, and `expand_grid` returned `EmaTrendConfig` objects. A strategy
  registered in `app/strategies/registry.py` could therefore be assigned to an engine and
  traded, but could never be swept or walk-forward validated — tradeable but unauditable,
  which is the worst of both.
- `run_parameter_sweep` and `run_walk_forward` both still defaulted an omitted grid to the
  trend strategy's `DEFAULT_GRID`, so an `ema_cross` sweep with no explicit grid would have
  been handed parameters it does not declare and refused. Both now derive the default from
  the resolved spec. Found by reading the call sites, not by a test.

### Changed
- `supported_strategies()` returns `tuple(registry.keys())`; `sweepable_params(spec)` and
  `default_grid(spec)` derive from the strategy's own declaration.
- `expand_grid` returns `list[dict[str, Any]]` instead of `list[EmaTrendConfig]`, takes
  `strategy=`, and validates **and constructs** each combination. Bounds alone cannot
  express a cross-field rule such as `ema_slow > ema_fast`; only the strategy knows that
  one. This is why `expand_grid({"ema_fast": [200], "ema_slow": [100]})` still raises.
- `required_warmup`/`required_bars`/`_data_sufficiency_error` take the spec and report the
  shortfall in the strategy's own parameter names rather than `ema_fast=`/`ema_slow=`.
- `SWEEPABLE_PARAMS` survives as a module constant for `app.backtest`'s export list, now
  computed from the registry instead of typed by hand.

### Not what the docs said
`docs/STRATEGIES.md` claimed there was no walk-forward harness. There was: `run_walk_forward`
already planned non-overlapping folds, selected in-sample, evaluated on the untouched window
that follows, and excluded warm-up bars from selection. The actual gap was strategy coverage.
The page now says so instead of understating the code.

### A generated grid is deliberately small
`default_grid` varies at most three parameters, two values each — eight combinations. A
generated 2^N grid is a compute trap once walk-forward multiplies it by folds and bars per
fold. The trend strategy keeps its hand-written `DEFAULT_GRID` (48); any other strategy gets
a derivable default, and an operator who wants a wider grid passes one.

### Tests
- `tests/test_walk_forward_strategies.py` (14 tests): every registered strategy must be
  sweepable; an unregistered one is refused; a grid may not offer a parameter from another
  strategy; both reports run for both strategies; and the anti-leakage properties walk-forward
  exists to provide are re-asserted — test windows never overlap, never precede their own
  training window, and every fold states the parameters it selected. Two of them go through
  the HTTP routes rather than the library, because that is the path the console uses:
  `/api/backtests/walk-forward` with `strategy="ema_cross"` returns 200 with folds, and an
  unregistered name returns 400 (not 500) with the name in the detail.
- `tests/test_sweep.py`'s grid test now asserts the intent instead of the class: the default
  grid still expands to the documented combinations, still builds the documented strategy,
  and a self-inconsistent pair is still rejected.
- Suite: 1,208 → **1,222 passing**.

---

## [Unreleased] — the strategy section can configure every strategy

### Added
- `StrategySettings.cross_lookback` — the one parameter `ema_cross` declares that the
runtime config schema did not hold. Until now the console advertised a parameter it
could not save; saving silently left the strategy on its default.
- `StrategySettings.values()` — the unfiltered view `build_strategy` reads, next to
`to_strategy_config()` which is now filtered to what `EmaTrendConfig` accepts (so a
field belonging to another strategy cannot raise `TypeError`).
- `runtime.strategy_values()` — the accessor the builder uses; `strategy_config()`
remains for callers that expect a trend config object.
- `field_metadata("strategy")` now returns a `strategies` list per field, so the
console can group the form and hide a control that does not apply to the selected
strategy.
- `tests/test_strategy_config_sync.py` (12 tests) — the drift guard.

### The drift guard

Adding a strategy with a new parameter now fails the suite until the console can
configure it. Four assertions run against the live registry on every test run: every
declared parameter exists as a schema field; every schema field is read by some
strategy; no schema bound is wider than the strategy's own bound; types and defaults
agree. One test registers a fake strategy with an unknown parameter and asserts the
check fails, so the guard is proven to bite rather than assumed to.

### Verified
- `build_strategy(key="ema_cross", values={"cross_lookback": 2})` builds the
crossover with its own parameter, and a value belonging to the trend strategy is
ignored rather than rejected — the section is shared by design.

---

## [Unreleased] — notification history and retention

### Added
- `notification_events` (migration `0016`, additive) — every emitted event becomes a
row *before* delivery is attempted, with severity, category, account, engine,
scrubbed fields and the delivery outcome. An event that could not be delivered is
now visible afterwards, which was the whole point.
- `app/observability/store.py` — record, mark delivery, query, summarise, prune.
Every function is best effort: a monitoring store that can raise would turn a
Telegram outage into a trading failure, and a test proves a broken store does not
break the caller.
- `GET /api/notifications/events` (filterable by event, severity, category,
account, delivery status, window), `GET /api/notifications/summary` (counts plus the
newest twenty, for a dashboard tile), `POST /api/notifications/retention`.
- `scripts/prune_notifications.py` with `--report` and `--dry-run`.
- `docs/NOTIFICATIONS.md`, `tests/test_notification_store.py` (21 tests).

### Changed
- `Notifier.send()` records the event first, then stamps `delivered`, `failed`,
`suppressed` or `skipped`. Return values and all existing behaviour are unchanged,
which is why the 39 notification/command-centre tests still pass untouched.

### Fixed
- **A secret in a field was still being stored.** Scrubbing the *value* is not
enough: once a password is a bare string there is no `key=value` pattern left for a
redactor to match. A field whose **name** says it is a secret
(`password`, `token`, `secret`, `api_key`, `authorization`, …) is now replaced with
`***REDACTED***` regardless of its shape. Found by writing the test first.

### Retention
- Two ceilings, because either alone is wrong: `keep_days` (a quiet month must not
pin rows forever) and `keep_max` (a noisy hour must not fill the disk). The HTTP
route enforces a floor so nobody can ask "keep almost nothing" and wipe history,
and pruning touches monitoring rows only.

---

## [Unreleased] — strategy registry and a second strategy

### Added
- `app/strategies/registry.py` — `StrategySpec` + `ParameterSpec` with declared
  bounds, explicit registration, and three refusals: unknown key
  (`STRATEGY_NOT_FOUND`), undeclared parameter (`PARAMETER_UNKNOWN`), out-of-range
  value (`PARAMETER_OUT_OF_RANGE`). A strategy whose own rules are inconsistent is
  refused at build time (`STRATEGY_PARAMETERS_REJECTED`).
- `app/strategies/ema_cross.py` — a genuinely different second strategy (fast/slow
  EMA cross with close confirmation), so "engines can use different strategies" is
  demonstrable rather than declared.
- `app/strategies/builtins.py` — explicit registration of both strategies with 13
  and 6 parameters respectively, including the bounds the console will render.
- `GET /api/strategies` and `GET /api/strategies/{key}` — read-only catalogue, with
  timeframe support checks and an honest note that symbol support is a broker
  question, not a strategy whitelist.
- `signals.strategy_version` (migration `0015`, additive) — a signal records the
  version that produced it, so a later logic change cannot rewrite history.
- `tests/test_strategy_registry.py` (26 tests), including the no-look-ahead
  contract for both strategies and an assertion that their signal sets differ.

### Changed
- `build_strategy()` resolves through the registry; the historical signatures still
  work (no arguments, a dataclass from a parameter sweep, or `key=` + `values=`).
- `engines/factory.py::_strategy` now honours the account's `strategy_key`.
- The per-scope `strategy` configuration section is interpreted by whichever
  strategy the account names: declared fields apply, undeclared fields are ignored,
  missing fields take the strategy's registered default. Documented in
  `docs/STRATEGIES.md`.

### Fixed
- The new strategy initially produced **no signals at all**: it looked for an
  `atr` column while the indicator set emits `atr14`, and for `time` while the
  frame carries `timestamp`. Both are now resolved by name. A test asserts the
  crossover produces signals, so this cannot regress silently.

---

## [Unreleased] — installable PWA (mobile step 1)

### Added
- `frontend/public/manifest.webmanifest` — `standalone`, scoped to `/app/`, real
names, theme colour, two shortcuts.
- Real PNG icons (`192`, `512`, maskable `512`, Apple `180`) generated by
`scripts/make_pwa_icons.py` with `zlib` + `struct`: there is no image library in
this environment, and a manifest pointing at a missing icon is not installable.
- `frontend/public/sw.js` — network-first navigation, offline fallback, cache-first
for content-hashed assets, and an explicit refusal to touch `/api/`, `/metrics`,
`/health`, `/livez`, `/ready`, any non-GET, or anything carrying `Authorization`
or `X-API-Key`.
- `frontend/public/offline.html` — states that the engines run on the server, so
losing signal is not losing trades, and that account data is never cached.
- Service worker registration in `main.jsx`, production build only (a worker
caching the dev module graph looks like a code change that did not apply).
- `tests/test_pwa_assets.py` (11 tests), including the cache-policy assertions.

### Verified
- `npm run build` emits `manifest.webmanifest`, `sw.js`, `offline.html`, the four
icons and an `index.html` that references them.
- Served by FastAPI with the right types: `application/manifest+json`,
`text/javascript`, `image/png`.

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
