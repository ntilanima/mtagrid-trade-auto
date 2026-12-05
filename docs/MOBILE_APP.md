# Mobile application — decision and plan

**Status: installable PWA implemented; no native shell yet.** The console ships a
web app manifest, real PNG icons, a service worker and an offline page, so it can
be installed to an Android home screen and opens without browser chrome.

A Capacitor (or native) shell is *not* built: there is no Android SDK in this
environment, and a scaffold that cannot be compiled would be a placeholder
declared complete — which the project's working rules forbid.

---

## 0. What exists today (verified)

| Piece | File | Behaviour |
|---|---|---|
| Manifest | `frontend/public/manifest.webmanifest` | `standalone`, scoped to `/app/`, three shortcuts (Overview at `/app/`, Command Centre, Risk) |
| Icons | `icon-192`, `icon-512`, `icon-maskable-512`, `apple-touch-icon` | real PNGs from `scripts/make_pwa_icons.py`, no image library |
| Service worker | `frontend/public/sw.js` | network-first navigation, offline fallback, **never touches `/api`** |
| Offline page | `frontend/public/offline.html` | says the engines run on the server, so losing signal is not losing trades |
| Registration | `frontend/src/main.jsx` | production build only, scope `/app/` |

`tests/test_pwa_assets.py` (11 tests) asserts the installability fields *and* the
cache policy: the worker must not know `/api/`, `/metrics`, `/health`, `/livez` or
`/ready`, must ignore non-GET, and must refuse anything carrying `Authorization`
or `X-API-Key`.

---

## 1. What the constraint actually is

The phone must be able to **watch and control** the platform. It must never be
required for the platform to run: engines live on the server, and nothing in
`app/engines`, `app/execution` or `app/risk` depends on a client being connected.
That part is already true and is the reason the mobile work is additive.

The standard MT5 **Android** application cannot host a desktop Expert Advisor, so
the phone cannot become the execution node. `docs/mt5/ARCHITECTURE.md` is
unchanged by this page.

---

## 2. Decision: Capacitor over the existing React console

| Option | Verdict | Why |
|---|---|---|
| **Capacitor** (WebView shell around the built `frontend/dist`) | **next step** | The console already exists and polls the API; Capacitor adds native push, secure storage, deep links and a Play-Store-shippable artefact without a second UI codebase |
| PWA (this milestone) | **done** | Installable today, no new dependency, and the safest cache policy available |
| React Native | rejected | A full second UI implementation for the same 19 screens, with its own state management and its own bugs |
| Flutter | rejected | Same, plus a third language in the project |
| Native Kotlin | rejected | Same, plus the console would then have to be maintained twice |

The one thing Capacitor genuinely costs is a WebView version floor on old
devices; that is a documented support matrix, not an architectural problem.

---

## 3. Prerequisite that must land first: authentication

A mobile client cannot carry the deployment's single shared API key. Shipping one
would break §28 (the device must not hold broker-level authority) and would make
every phone a full-authority operator.

So the order is:

1. **M1a — auth**: `users`, `device_registrations`, `auth_sessions`; JWT access
   token + refresh; per-device revocation; roles (`viewer`, `operator`,
   `admin`); the existing shared key kept only for server-to-server use.
2. **M4a — shell**: Capacitor wrapper, secure token storage (Keystore), CI build.
3. **M4b — control**: engine start/stop/pause with a confirmation step, config
   editing against the existing scoped registry, risk displays.
4. **M4c — notifications**: FCM push fed by the same `notification_events` rows
   Telegram will use.
5. **M4d — local paper engine**: an on-device simulation using the same indicator
   and strategy code compiled to JS, clearly labelled *local*, never presented as
   broker performance, and written to survive process death — no background
   service, no "always-on" claim.

---

## 4. What the app may and may not do

| May | May not |
|---|---|
| Read every `/api/*` GET the console reads | Hold broker credentials |
| Start/stop/pause its own engines | Place, modify or close an order directly (no such endpoint exists) |
| Change configuration within validated bounds | Raise risk limits without the recorded authorisation |
| Receive push notifications | Be the authority for a live-trading decision |
| Run a local paper simulation | Claim continuous operation while backgrounded |

Android will suspend background work. The app must say so, and any local
simulation must persist its state on `onPause` rather than pretend it kept
running.

---

## 5. Security requirements for the mobile build

* Tokens in Android Keystore, never in `SharedPreferences` or logs.
* Certificate pinning optional but recommended for `auto.mtaagrid.com`.
* No secrets in the APK: `grep` the artefact for `API_KEY`, `password`, `token`
  in CI before publishing.
* Biometric/PIN gate on open, session timeout on inactivity.
* Remote revocation: revoking a device in the console must invalidate its refresh
  token at the next request, not at the next app update.
* The backend stays the final authority for every action; the app is a client.

---

## 6. Build plan (two weeks of work, once auth exists)

| Step | Deliverable | Test |
|---|---|---|
| 1 | `capacitor.config.json`, `android/` project, `npm run build && npx cap sync` | app boots against a local API |
| 2 | Auth screens + token storage | invalid token → 401 handled, no crash |
| 3 | Command centre + engines + risk screens | figures match the console exactly |
| 4 | Engine control with confirmation | a stop reaches the API and the state changes |
| 5 | FCM push | a test push arrives with the app closed |
| 6 | Local paper engine | state survives backgrounding honestly |
| 7 | CI artefact + secret scan | `grep` for secrets returns nothing |

Until step 1 lands, the honest mobile position is: **responsive web console,
installable as a shortcut, no native features.**
