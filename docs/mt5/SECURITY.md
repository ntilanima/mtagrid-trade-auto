# MT5 connector — security

The threat this document addresses is simple: **an account with real money being
reached by accident.** Nothing here is about defending against a determined
attacker with the API key; that is covered in `docs/SECURITY_MODEL.md`. This page
is about the failure modes that happen when everyone is trying to do the right
thing.

---

## 1. Four independent refusals against a live account

A live MT5 account must defeat all four. They do not share a flag, a helper or a
cache, so a bug in one cannot arm the others.

| # | Where | What it refuses on | Code |
|---|---|---|---|
| 1 | `Settings` validator | `MT5_LIVE_TRADING_ENABLED=true` without the conjunction, `MT5_ENVIRONMENT=live` and `MT5_SIMULATED=false` — the application does not start | `app/config.py` |
| 2 | `MT5ConnectionManager.require_permitted` | `MT5_ENABLED` false, `MT5_ENVIRONMENT=unset`, or `live` without `MT5_LIVE_TRADING_ENABLED` + the conjunction | `app/broker/mt5_connection.py` |
| 3 | `verify_demo_environment` / `verify_live_environment` | Any payload that does not explicitly say the environment the session declared, including a missing field | `app/broker/mt5_connection.py` |
| 4 | `MT5AccountAdapter._account_from` (and the bridge terminal) | The same verification, at the execution gate, in both directions | `app/broker/mt5_account.py`, `bridge/mt5_bridge/terminal.py` |
| 5 | `parse_request` + `MT5Terminal` on the gateway | A live session request without `MT5_BRIDGE_ALLOW_LIVE=true` and without a `live_authorised` claim; a live declaration that finds a demo account (and the mirror) | `bridge/mt5_bridge/accounts.py`, `bridge/mt5_bridge/terminal.py` |

Plus the API layer: `/api/mt5/accounts/{id}/…` answers `403 LIVE_ACCOUNT_LOCKED`
for an account whose record says `live` when the conjunction or that account's
authorisation is missing, before any session is touched. Since AM-2 that is a
*condition*, not a permanent refusal: once the conjunction holds and the account
is authorised, the live session opens.

---

## 2. Fail-closed rules, in one place

| Rule | Implementation |
|---|---|
| Missing configuration means disabled | `mt5_enabled: bool = False`, `mt5_environment = "unset"` |
| "Unset" is not "demo" | `str(environment) != "demo"` → refusal |
| An unverified account is not reported as connected | `DEMO_VERIFIED` requires `verified_demo is True` |
| A heartbeat that stops proving demo demotes the link | `MT5ConnectionManager.heartbeat` |
| An unreadable credential blob is a refusal, not an empty password | `AccountService.get_credentials` raises |
| Live trading cannot be switched on from the console | no such field exists in the runtime schema |
| A test or mock cannot enable live | gates read the process environment, not a request body |

---

## 3. No order surface

`app/safety.py` refuses any request whose path contains `orders`/`order`,
`execute`, `execution`, `live`, `funding`, `withdraw`, `deposit` or `transfer`.
The MT5 router therefore exposes reads and session control only, and
`tests/test_mt5_api.py` asserts both that those paths are refused *and* that no
route in `routes_mt5.py` matches the forbidden pattern. Renaming a route to dodge
the guard would be a security regression dressed as a feature.

---

## 4. Credentials

* Stored per account as a Fernet ciphertext (`account_credentials`), never in a
  plaintext column, never in `.env` for a registered account.
* `MT5` accepts exactly `login`, `password`, `server` — a typo is rejected by
  `CREDENTIAL_FIELDS` rather than silently stored.
* Responses return a *description* of what is stored (`fields`, masked `hint`),
  never a value. `MT5Link` masks the login to the last four digits, and
  `to_dict()` is what the console and the logs see.
* The bridge receives the password only inside `mt5.initialize(...)`; it is not
  logged, not echoed in `/health`, and not returned by `/account`.
* A wrong `CREDENTIAL_ENCRYPTION_KEY` produces `CREDENTIAL_DECRYPT_FAILED`, not a
  fallback to plaintext.

---

## 5. The bridge channel

`bridge/mt5_bridge/app.py`:

* binds `127.0.0.1` by default — a public bind is an explicit operator decision;
* requires `Authorization: Bearer <MT5_BRIDGE_TOKEN>` on every route except
  `/livez`, compared with `hmac.compare_digest`;
* an empty or short token fails at start-up **and** denies every request, so an
  unconfigured bridge fails closed;
* optional TLS via `MT5_BRIDGE_TLS_CERTFILE` / `_KEYFILE`;
* per-account worker processes: one terminal per account, so one crash is one
  account.

If the bridge and the terminal are on different networks, put them behind a VPN
or a TLS reverse proxy. The bearer token is a shared secret, not a substitute for
network isolation.

### On the EA bridge (option C)

If an MQL5 Expert Advisor is used instead, it must authenticate **every** message
with a shared secret plus a monotonic nonce, reject commands older than a few
seconds (replay protection), and never expose an unauthenticated execution
endpoint. This repository does not implement that transport, and the reason is
recorded in `ARCHITECTURE.md`: MQL5 has no server sockets, so the current
request/response contract cannot be served by an EA without new plumbing on both
sides.

---

## 6. What is *not* protected

* **A single shared API key.** There is no user model, so any holder of the key
  can open sessions and change risk settings. This is a known gap recorded in the
  MtaaGrid audit (finding S1) and is unchanged by the MT5 work.
* **The workstation `.env` has the demo execution layer armed** with real demo
  tokens (`EXECUTION_LAYER_ENABLED=true`, `CTRADER_EXECUTION_SIMULATED=false`).
  The test suite pins every gate off (`tests/conftest.py`), so a test run cannot
  place an order; an operator click can. Keep `MT5_SIMULATED=true` until you are
  deliberately testing session control.
* **No live-trading activation mechanism exists.** That is a scope decision for
  this milestone, not an oversight.
