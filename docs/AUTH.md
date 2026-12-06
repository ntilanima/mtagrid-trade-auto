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

**The console is a lock screen until a credential exists.** `/app` renders a
public page (what the platform is, plus *Sign in*, *Create account* and *Use an
API key*); the console shell and its pages do not mount behind it. `/api/status`
and `/api/meta` are not polled while locked, so a signed-out tab produces no 401
noise. Signing in — or applying the API key — reveals the shell; signing out
returns to the lock screen. The lock screen is presentation only: the API still
enforces every rule, and no control there can trade.

---

## 6. Lockout and enumeration

Eight failed logins (configurable) lock the account for fifteen minutes. A wrong
password and an unknown email return the **same** code, the same message and cost
the same scrypt work, so the endpoint cannot be used to discover which addresses
exist.

---

## 7. What is still missing

* **Password reset is Telegram-only.** Forgot-password and forgot-email are
  delivered to the linked chat (§8.7). A deployment without a bot token, or an
  account that is not linked, still needs an operator (`--reset`).
* **No MFA.** The token is the only second factor. Telegram verifies an
  *account* once (M1b); it is not asked for on every login.
* **No per-account authorisation.** A user sees every account in their
  `owner_scope`; there is no "this user may only see account X". Self-registered
  accounts join the deployment scope, which is why registration is off by
  default.
* **No audit row per login.** Logins are structured log lines
  (`event=auth_login`) and not yet a `notification_events`-style table.
* **The key is still the whole deployment.** Anyone holding the API key bypasses
  roles by design; that is why the mobile app must use tokens.

---

## 8. Self-registration and Telegram verification (M1b)

A person may create their own account and prove it with a one-time code
delivered to their Telegram chat. **Both halves are off by default**, and neither
one is a permission:

| Flag | Default | Effect when on |
|---|---|---|
| `AUTH_REGISTRATION_ENABLED` | `false` | exposes `POST /api/auth/register` and `POST /api/auth/verification/resend` |
| `AUTH_TELEGRAM_VERIFICATION_ENABLED` | `false` | a new account cannot sign in until it enters a code |

`AUTH_REGISTRATION_ENABLED=true` **requires** `AUTH_USERS_ENABLED=true` and a
`AUTH_JWT_SECRET`; the application refuses to boot otherwise (a sign-up form whose
accounts cannot sign in is a dead end). Enabling verification **requires a bot
token** — `AUTH_TELEGRAM_BOT_TOKEN`, falling back to `TELEGRAM_BOT_TOKEN`.

### 8.1 The flow

1. `POST /api/auth/register` — email, password (≥ 12 chars), an optional display
   name and a numeric `telegram_chat_id`. The account is created with
   `AUTH_REGISTRATION_ROLE` (default `viewer`) and `is_verified=false`.
2. The platform sends a six-digit code to that chat. **Only its SHA-256 is
   stored** (`auth_verifications.code_hash`); the code exists in memory and in
   the message, nowhere in the database.
3. `POST /api/auth/verify-telegram` — email + code. On success the account is
   verified and the code is consumed. Wrong codes increment `attempts`; at
   `AUTH_VERIFICATION_MAX_ATTEMPTS` the code is locked and a new one must be
   requested.
4. `POST /api/auth/login` — verifies the password, then (with
   `AUTH_TELEGRAM_LOGIN_REQUIRED=true`) returns a Telegram challenge instead of
   tokens. Before verification the same call returns **`ACCOUNT_UNVERIFIED`
   (403)**, and only *after* the password has been checked, so it cannot be used
   to learn that an address exists.
5. `POST /api/auth/login/verify` — email + the login code → token pair.

**Promotion.** A self-registered account is a `viewer`: it reads and cannot change
anything. Promoting it is a host operation, not an API one:

```
python scripts/create_user.py --email person@example.com --role operator
```

That changes the role in place and revokes every session for that user, because an
access token carries the role it was issued with — a demotion must not wait for
expiry, and a promotion must not be shadowed by an older viewer token. A role can
never enable live trading (Constitution Article 1); it only decides who may change
configuration and start engines.

`POST /api/auth/verification/resend` re-issues a code, invalidating the previous
one, and is throttled by `AUTH_VERIFICATION_RESEND_SECONDS`. Its response is
deliberately uniform for an unknown or already-verified address.

### 8.2 Telegram is a delivery channel, not a command channel

The verification bot is **outbound only**. It has no webhook, accepts no reply
and cannot trigger any action; a Telegram message can never open, close, resize
or release anything (`app/auth/telegram.py`). Codes expire
(`AUTH_VERIFICATION_CODE_TTL_SECONDS`) and are single-use.

To receive a code, the person must have started a chat with the bot; the Bot API
cannot open a conversation. That is why registration asks for a **numeric chat
id** and refuses `@username`, which would promise a delivery the platform cannot
make.

### 8.3 What verification does *not* change

A verified account is still `viewer` by default and still cannot enable live
trading. Live money remains the conjunction in Constitution Article 1 — process
environment, per-account authorisation and the durable kill switch — and none of
it is reachable from a role or a Telegram code. Self-registered accounts join the
deployment `owner_scope`; only enable this route where that is acceptable.

### 8.4 Configuring it from the console

**Settings → Telegram** configures the bot without editing `.env`
(`GET/PUT/DELETE /api/telegram`, `POST /api/telegram/test`). The bot token is a
credential, so it is **encrypted at rest** (Fernet, the broker-credential cipher),
**never returned** (only `****abcd` and a source), **validated with `getMe` before
it is stored**, and **redacted** in the audit row. Saving it fails closed with
`503 CREDENTIAL_KEY_MISSING` if no `CREDENTIAL_ENCRYPTION_KEY` exists rather than
storing it in the clear. `DELETE /api/telegram` removes the override and falls
back to `.env`; an empty token box keeps the stored one. The same panel toggles
`verification_enabled` and sends a test message, and it reports `orders_sent: 0`
because the channel cannot trade. See `docs/NOTIFICATIONS.md` §7.

### 8.5 Every login is password + a Telegram code

With `AUTH_TELEGRAM_LOGIN_REQUIRED=true` (it requires verification and a bot
token), `POST /api/auth/login` **never issues tokens**:

1. the password is verified (wrong password / unknown address stay identical);
2. an unverified account gets `ACCOUNT_UNVERIFIED`, an unlinked one gets
   `TELEGRAM_NOT_LINKED`;
3. otherwise a one-time `login` code is sent to the linked chat, and the response
   is `{"challenge": "telegram", "delivered": …}`;
4. `POST /api/auth/login/verify` consumes that code and issues the token pair.

The flag is read directly (not "flag and a token exists"), so deleting the bot
token fails closed — a login is refused rather than let through without its
second factor. **The deployment API key is unchanged**: it is machine authority
for a host/script and remains the bootstrap path when an account is not yet
linked.

### 8.6 Linking a Telegram chat from the console — by phone number

No chat id is typed, and the phone number is **not typed either**. A new account
(or an existing, unlinked one) links in the browser:

1. `POST /api/auth/register` (no chat id) or `POST /api/auth/telegram/link/start`
   (email + password) returns a single-use token and a `https://t.me/<auth bot>?start=<token>`
   deep link (`AUTH_TELEGRAM_BOT_TOKEN`, `TELEGRAM_LINK_TOKEN_TTL_SECONDS`).
2. The person opens it and presses **Start**; Telegram delivers `/start <token>`
   to the auth bot.
3. The server records the chat and sends a **Share phone number** reply-keyboard
   button (`request_contact`). The person taps it; Telegram returns **their own**
   number. A forwarded contact card is ignored (`contact.user_id` must equal the
   sender id), so nobody can link a number that is not theirs.
4. The console polls `GET /api/auth/telegram/link/status?token=…`. The response
   reports `stage: "start"` until Start is seen, then `stage: "phone"` until the
   contact arrives. On the contact it binds `telegram_chat_id` **and**
   `telegram_phone`, then sends the next code: a **registration** code for an
   unverified account, a **login** code for a verified one.
5. The dialog moves to the code step. The stored number is only ever returned
   masked, as `telegram_phone_masked`.

`telegram_phone` is a nullable-with-default column (`migrations/versions/0019_telegram_phone.py`),
so an upgraded database keeps every user.

**Sign-up requires `phone`** in international format — `POST /api/auth/register`
returns `422` without it. The number Telegram shares is compared with it:

* an **unverified** account (sign-up in progress) is **corrected** to the
  Telegram-verified number, and the link response says `phone_corrected: true`;
* a **verified** account's stored number must match, or the link is refused with
  `PHONE_MISMATCH` (an established number is never silently replaced).

`phone` and `telegram_phone` are stored as digits and returned only masked, with
`phone_verified: true` when they match (`migrations/versions/0020_user_phone.py`).

### 8.7 Forgot password and forgot email

Recovery uses the **linked Telegram chat**, because that is the verified second
factor and there is no email/SMTP provider in the tree. It is available when
`password_reset_available` is true (human login exists and a bot token is set);
otherwise the routes answer `503 RECOVERY_UNAVAILABLE` and an operator resets the
password from the CLI.

| Method | Path | Body | Effect |
|---|---|---|---|
| `POST` | `/api/auth/password/forgot` | `{email}` | a **reset code** is sent to the chat linked to that account |
| `POST` | `/api/auth/password/reset` | `{email, code, password}` | consumes the code, replaces the password, revokes every session |
| `POST` | `/api/auth/email/recover` | `{phone}` | sends the **registered email** to the chat linked to that number |

Design rules:

* **Uniform answers.** `forgot` and `recover` return the same generic body whether
  or not the address/number exists, is active or is linked, so they cannot be used
  to enumerate accounts.
* **A reset never logs you in.** It replaces the hash and revokes every session;
  the person then signs in with the new password and a fresh Telegram login code.
* **The password is validated first.** A too-short new password is refused
  (`PASSWORD_REJECTED`) without consuming the reset code.
* **Codes are purpose-scoped.** `password_reset` codes cannot be used as a login
  or registration code, and issuing a new one invalidates the previous one.
* **Email is only revealed to the chat.** `email/recover` sends the address to the
  linked Telegram chat; it never returns it to the caller, so knowing a phone
  number is not enough to learn the email.
* **Unlinked accounts** cannot receive either message; an operator uses
  `python scripts/create_user.py --email … --reset --ask`.

`getUpdates` is read **only** to complete a link. It is not a command channel: a
received message cannot place, close or resize an order, change a setting or
release a switch. Up to 100 unconfirmed updates are scanned per poll, serialised
by one process lock; with a high sign-up rate a Telegram webhook is the better
transport, and that is deliberately not added here.

