# MtaaGrid Auto — Security Model

**Threat model in one sentence:** the asset is a broker account and the code
that can move money; the adversary is anyone who can reach the HTTP surface, any
process that can read the filesystem, and any bug that can silently re-arm
execution after a restart.

---

## 1. Trust boundaries

```
browser ──HTTP(S)──► [auth | rate limit | body cap | headers | correlation] ──► FastAPI routes
                                                                                  │
                            execution authorisation (7 independent controls) ◄──────┘
                                              │
                                    risk gate (pure, fail-closed)
                                              │
                                   broker adapter (demo-gated)
```

1. **Browser ↔ server.** Untrusted. The dashboard is a convenience; every rule
   it displays is enforced server-side.
2. **Server ↔ broker.** Authenticated by credentials in the environment only.
   A connected account is **not** an authorisation to trade.
3. **Server ↔ database.** Trusted host-local resource; credentials via URL.
4. **Logs / notifications.** Egress that must never carry a secret.

---

## 2. Authentication

* `API_AUTH_ENABLED=true` + `API_KEY` (`SecretStr`, ≥ 24 chars) is required by
  every `/api` route and every control action.
* Accepted as `X-API-Key` or `Authorization: Bearer`.
* Comparison is `hmac.compare_digest` against the current key and an optional
  previous key (rotation window); it never short-circuits.
* Public paths: `/` (which redirects to the console), `/dashboard`, `/console`,
  `/health`, `/healthz`, `/livez`, `/ready`, `/favicon.ico`, `/static/*` and the
  console bundle under `/app/*`, plus `/docs` when docs are enabled. They expose
  booleans and static assets only; the console holds no data until it can present
  a key.
* Failure responses are `401` with `AUTH_REQUIRED`/`AUTH_INVALID`; they never
  reveal whether a key exists or which part was wrong.
* `APP_ENV=staging|production` **refuses to start** without authentication.

**Browser handling of the key.** The console keeps it in `sessionStorage` for the
current tab, sends it only to the same origin in `X-API-Key`, and never writes it
into the DOM, a log or a URL. It is dropped when the tab closes.

**Limitation (documented):** one shared key means no per-operator attribution.
A multi-operator deployment needs an identity provider and an audit trail of
*who* halted or released the switch.

---

## 3. Authorisation: seven independent controls

An order can only be submitted when all of these hold **independently**:

| # | Control | Setting | Default |
|---|---|---|---|
| 1 | Trading mode is research/paper | `TRADING_MODE` | `paper` |
| 2 | Legacy execution flag is off | `EXECUTION_ENABLED` | `false` (must be) |
| 3 | Execution layer is enabled | `EXECUTION_LAYER_ENABLED` | `false` |
| 4 | Broker environment | `EXECUTION_ENVIRONMENT` | `demo` |
| 5 | Live acknowledgement phrase | `LIVE_TRADING_ACKNOWLEDGEMENT` | empty |
| 6 | Broker-specific approval | `CTRADER_EXECUTION_ENABLED` (+`CTRADER_API_APPROVED`) | `false` |
| 7 | Adapter is simulated / real | `MT5_SIMULATED`, `CTRADER_EXECUTION_SIMULATED` | `true` |

`ExecutionAuthorisation.permits_broker(name)` resolves 1–7 per broker, so
cTrader stays refused while MT5 is permitted, and an unknown broker is refused.
`deny_reason()` returns a stable code (`EXECUTION_LAYER_DISABLED`,
`CTRADER_EXECUTION_DISABLED`, …) for logs and the dashboard.

**Live trading is authorised only by the AM-1 conjunction.** `LIVE_TRADING_ENABLED=true`
alone is not enough: `APP_ENV` must be `staging`/`production`,
`EXECUTION_LAYER_ENABLED=true`, `EXECUTION_ENVIRONMENT=live`, the acknowledgement
phrase must match, the API must be authenticated, and the retired
`EXECUTION_ENABLED` switch must stay false (see `Settings.live_blocking_reasons`).
`EXECUTION_ENABLED=true` is still rejected at configuration time. Each account
then needs its own recorded live authorisation and a released kill switch; an
MT5 live session additionally needs `MT5_BRIDGE_ALLOW_LIVE=true` on the Windows
gateway, and every adapter refuses an account whose reported environment
disagrees with the declaration.

---

## 4. Transport and browser hardening

| Control | Value |
|---|---|
| Rate limit | fixed window per client; writes get ¼ of the read budget; `429` + `Retry-After` |
| Body cap | `MAX_REQUEST_BYTES` (default 1 MiB), `413` before parsing |
| Headers | `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, COOP/CORP |
| CSP | `default-src 'self'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'` |
| Caching | `Cache-Control: no-store` on `/api` |
| HSTS | only when the request arrives over TLS |
| CORS | explicit allow-list; wildcard refused outside development; `allow_credentials=False` |
| Host header | `ALLOWED_HOSTS` via TrustedHost when configured |
| Docs | OpenAPI/Swagger disabled in production |
| Third-party assets | none at runtime (chart library vendored, SHA-256 recorded) |

---

## 5. Secrets

* Every credential is a pydantic `SecretStr`; `repr` never prints it.
* `.env` is git-ignored; `.env.example` contains placeholders only.
* `RedactionFilter` scrubs token-like values (`token=`, `password=`, `Bearer …`)
  from every log record, including tracebacks.
* API responses are tested to contain no configured secret
  (`test_no_secret_appears_in_a_public_response`).
* Telegram messages are scrubbed with the same filter.
* The bot token travels only in the request URL to Telegram, never in a log line
  and never in the message body.

---

## 6. Failure posture (fail closed)

| Situation | Behaviour |
|---|---|
| Configuration is inconsistent | process refuses to start |
| Auth enabled with a weak/missing key | process refuses to start |
| Kill-switch record unreadable | engine starts **halted** |
| Daily counter unreadable | submission refused (`DAILY_STATE_UNAVAILABLE`) |
| Daily P&L baseline unreconciled | submission refused |
| Kill-switch release cannot be persisted | release refused |
| Broker not connected | submission refused |
| Market data stale (real feed) | signal refused (`DATA_FRESH`) |
| Quote stale | signal refused (`QUOTE_FRESH`) |
| Broker timeout | reservation stays open, no blind retry |
| Notification delivery fails | logged and swallowed (never fatal) |

---

## 7. Audit trail

* `execution_records` — idempotency key, request snapshot, broker response,
  status, mode, timestamps (committed **before** the broker is contacted).
* `execution_control` — who/when the switch moved, and the day's trade count.
* `tracked_positions` / `broker_daily_state` — broker truth for P&L and drawdown.
* `signals` — every evaluated setup with the gate verdict and the data source.
* `settings_audit` — every runtime-settings change (accepted **and** rejected):
  group, redacted old/new values, actor, source, validation result, timestamp.
  Secrets are never part of the settings document, so they cannot appear here.
* Structured logs with `X-Request-ID`, `event`, `broker`, `client_order_id`.

---

## 7b. Runtime settings surface

`/api/settings` lets an operator change behaviour without editing `.env`. It is
protected by the same authentication and rate limiter as every other `/api`
route, and constrained by design:

* the schema contains **no** execution-enabling field and **no** credential;
* two independent validations run server-side (typed bounds, then cross-group
  rules), so a caller that bypasses the browser still cannot store an unsafe
  value;
* a request naming a safety key is rejected with `UNKNOWN_SETTING`;
* routing may only target a broker the deployment already authorises;
* every attempt is audited, and a rejected attempt is audited too;
* a stored group that fails validation on load falls back to defaults, logs and
  audits the rejection — it never half-applies;
* the execution tab's group is named `restrictions` so its URL cannot collide
  with the forbidden-path guard for order/execution routes.

## 7c. Deployment transport surface (admin)

`/api/deployment/mt5-transport` is the only browser-writable control that decides
**where** MT5 traffic goes. It is deliberately narrow:

* **admin only**: the API key counts as admin (machine authority); a user token
  must carry the `admin` role. An `operator` may change runtime settings but not
  the transport, because it decides the endpoint every order is sent to;
* **no execution authority**: it writes `MT5_BRIDGE_URL`, `MT5_BRIDGE_TOKEN` and
  `MT5_SIMULATED=false` — it cannot enable live trading, change the conjunction,
  an account's authorisation, the kill switch or the ledger;
* **a process setting, and it says so**: the write goes to
  `DEPLOYMENT_ENV_FILE`, a timestamped backup is taken first, and the response
  carries `restart_required: true`. A running process keeps the endpoint it
  loaded; `restart_pending` in `GET` reports the gap between file and process;
* **validated before it writes**: scheme, host, no URL credentials, no
  query/fragment, plain `http` only to a loopback/private host, token ≥ 16
  characters, and the file must be writable by this process;
* **no secret in any response or audit row**: a 12-character fingerprint and a
  last-four mask only;
* **audited in both directions**: refused attempts are recorded too
  (`settings_audit`, `source: deployment-api`), with the blocker text;
* **fails closed where it cannot work**: the production compose runs the app
  `read_only` with the env file injected rather than mounted, so the endpoint
  reports `writable: false` and the console shows the host CLI instead.

## 8. Known gaps

1. Single shared API key (no per-user identity).
2. Rate limiter is in-process (single instance only).
3. No automated dependency CVE scan in CI.
4. `/api/meta` intentionally publishes non-sensitive configuration.
5. No WAF / IP allow-list at the application layer — put one in the reverse
   proxy if the deployment is internet-facing.
