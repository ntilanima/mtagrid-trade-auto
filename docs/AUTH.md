# Authentication (M1a)

**Status: implemented and tested; not yet enabled on any deployment.** Users are
off by default (`AUTH_USERS_ENABLED=false`), so today the platform behaves exactly
as it did before — one API key. This page documents the second credential and the
rules around it.

---

## 1. Why a second credential exists

The platform shipped with a single deployment API key. That is fine for a script
and wrong for a phone:

* a phone would have to carry deployment-level authority in its storage;
* a lost phone could only be dealt with by rotating the key for every client;
* audit rows could not name a person.

So there are now two credentials with deliberately different reach:

| Credential | Sent as | Authority | Intended for |
|---|---|---|---|
| API key | `X-API-Key` or `Bearer` | everything the API exposes | servers, scripts, the host console |
| User access token | `Authorization: Bearer` | read always; write only for `operator`/`admin` | a person, an Android app |

Neither can enable live trading. That is not a permission this layer holds: the
gates come from the process environment (`app/execution/authorisation.py`).

---

## 2. Roles

| Role | Read | Write (POST/PUT/PATCH/DELETE) | Manage users/devices |
|---|---|---|---|
| `viewer` | yes | **no** (403 `ROLE_REQUIRED`) | no |
| `operator` | yes | yes | no |
| `admin` | yes | yes | yes |

A role change takes effect on the caller's **next request**, not at token expiry:
`verify_access_token` compares the token's role with the stored one and refuses a
stale token (`TOKEN_STALE`).

---

## 3. Tokens

**Access token** — HS256 JWT, 30 minutes by default
(`AUTH_ACCESS_TOKEN_SECONDS`). Claims: `sub`, `role`, `scope`, `typ`, `sid`
(session), `dev` (device), `jti`, `iat`, `exp`.

The implementation refuses the classic failure modes rather than trusting the
header:

* `alg` is never read from the token — HS256 only, so `alg: none` and
  algorithm-confusion have nothing to exploit;
* `exp` is mandatory, and a missing expiry is a refusal;
* `iat` may not be more than 60 s in the future;
* the signature is compared with `hmac.compare_digest`.

**Refresh token** — 48 bytes of `secrets.token_urlsafe`, stored **only** as a
SHA-256 hash, valid 14 days by default. It is single-use: refreshing rotates it,
and presenting an already-rotated token is treated as theft — the whole lineage
for that user is revoked in the same transaction (`REFRESH_REPLAYED`).

**Passwords** — `hashlib.scrypt` (n=2¹⁴, r=8, p=1), stored as
`scrypt$n$r$p$salt$hash`. No dependency was added; the parameters travel with the
hash, so they can be raised later and applied on next login (`needs_rehash`).

---

## 4. Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/api/auth/login` | public | email + password → token pair |
| POST | `/api/auth/refresh` | public | rotate the refresh token |
| POST | `/api/auth/logout` | required | revoke this lineage |
| GET | `/api/auth/me` | required | who am I |
| GET | `/api/auth/devices` | required | this user's devices |
| POST | `/api/auth/devices` | required | register a device |
| DELETE | `/api/auth/devices/{id}` | required | revoke a device (and its sessions) |
| GET | `/api/auth/users` | admin | list users |
| POST | `/api/auth/users` | admin | create a user |

`login` and `refresh` are public only because a client cannot present a token
before it holds one. `logout` is **not** public: ending a session requires a
session.

Failure codes are stable and mapped to status codes in `app/api/routes_auth.py`:
`CREDENTIALS_INVALID` 401, `ACCOUNT_LOCKED` 429, `ACCOUNT_DISABLED` 403,
`REFRESH_REPLAYED` 401, `DEVICE_REVOKED` 403, `AUTH_DISABLED` 503.

---

## 5. First user

There are **no default credentials**. The first operator is created on the host:

```bash
python scripts/create_user.py --email ops@example.com --role admin --ask
```

Then, in `.env`:

```env
API_AUTH_ENABLED=true
API_KEY=<already set>
AUTH_USERS_ENABLED=true
AUTH_JWT_SECRET=<python -c 'import secrets; print(secrets.token_urlsafe(48))'>
```

The application refuses to start when users are enabled without a secret, or
without API auth — a login that nobody can verify is worse than no login.

```bash
curl -s -X POST localhost:8000/api/auth/login -H 'content-type: application/json' \
  -d '{"email":"ops@example.com","password":"…","device_fingerprint":"pixel-7a","device_platform":"android"}'
curl -s localhost:8000/api/auth/me -H "Authorization: Bearer <access_token>"
```

---

## 5a. The console's sign-in

The operator console (`/app`) asks the server which credential to request rather
than guessing:

| Call | Auth | Answers |
|---|---|---|
| `GET /api/auth/status` | **public** | `api_key_required`, `users_enabled`, `user_login_available`, `roles` |
| `POST /api/auth/login` | public | the token pair + the caller's identity |
| `POST /api/auth/refresh` | public | a rotated pair (replay revokes the lineage) |
| `POST /api/auth/logout` | required | ends this session |

`/api/auth/status` is the only public addition, and it is deliberately
uninformative: three booleans about the deployment and nothing about a person,
an address or a lockout. Without it the console could only discover the presence
of a login by receiving a 401 — which cannot distinguish "wrong password" from
"no users on this deployment".

Behaviour, in order:

1. `user_login_available` is **true** → the console draws the password form
   (`frontend/src/components/LoginDialog.jsx`), storing the access and refresh
   tokens in `sessionStorage` and sending `Authorization: Bearer`. A 401 on a
   protected route triggers **one** silent refresh-and-retry, never a loop.
2. `user_login_available` is **false** → the API-key prompt remains, exactly as
   before. A deployment with users switched off never sees a form nobody can
   satisfy.
3. Either way the header shows who is acting (email + role) with a sign-out
   action, and neither credential can enable live trading: the gates are read
   from the process environment, and `tests/test_console_auth.py` asserts the
   console never claims otherwise.

The device fingerprint is a random label stored in `localStorage` so an operator
can revoke **this browser** without rotating a key shared by every client. It is
not a security factor and the server treats it as a name.

---

## 6. Lockout and enumeration

Eight failed logins (configurable) lock the account for fifteen minutes. A wrong
password and an unknown email return the **same** code, the same message and cost
the same scrypt work, so the endpoint cannot be used to discover which addresses
exist.

---

## 7. What is still missing

* **No password self-service** — an operator resets a password from the CLI
  (`--reset`), which also revokes every session.
* **No MFA.** The token is the only second factor.
* **No per-account authorisation.** A user sees every account in their
  `owner_scope`; there is no "this user may only see account X".
* **No audit row per login.** Logins are structured log lines
  (`event=auth_login`) and not yet a `notification_events`-style table.
* **The key is still the whole deployment.** Anyone holding the API key bypasses
  roles by design; that is why the mobile app must use tokens.
