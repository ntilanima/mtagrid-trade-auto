# M8 — Live enablement (AM-1)

**Status:** complete · 2026-12-06
**Amends:** `docs/CONSTITUTION.md` Article 1 (Amendment AM-1)
**Companion:** `docs/WHITEPAPER.md` §6/§8/§9 · `docs/SAFETY.md` · `docs/EXECUTION.md`

---

## 1. Why

M1–M7 shipped a platform whose every live path was *refused in code*: the
validators rejected `LIVE_TRADING_ENABLED`/`MT5_LIVE_TRADING_ENABLED`, the
cTrader transports refused a live host, the MT5 adapter refused a live account
before connecting, and the engine factory raised `LIVE_ACCOUNT_LOCKED` for a
live account. That is the correct posture for a research build. It is the wrong
posture for a production build: an operator with a funded account and real
credentials could not trade, and the "live authorisation" workflow could only
ever record a request.

M8 replaces *impossibility* with *non-accidentality*: live money is reachable,
but only through a ten-condition conjunction, one per-account authorisation, and
no HTTP order route.

## 2. The conjunction (single implementation)

`Settings.live_trading_permitted` — implemented once, consumed by every gate:

| # | Condition | Where |
| --- | --- | --- |
| 1 | `APP_ENV` in {staging, production} | `LIVE_ENVIRONMENTS` |
| 2 | `LIVE_TRADING_ENABLED=true` | `Settings` |
| 3 | `EXECUTION_LAYER_ENABLED=true` | `Settings` |
| 4 | `EXECUTION_ENVIRONMENT=live` | `Settings` |
| 5 | `LIVE_TRADING_ACKNOWLEDGEMENT` = documented phrase | `live_acknowledgement_ok` |
| 6 | `API_AUTH_ENABLED=true` with a legal key | `api_keys` |
| 7 | `EXECUTION_ENABLED=false` (retired research flag) | `Settings` |
| 8 | that account is authorised (actor + timestamp) | `trading_accounts.live_trading_authorised` |
| 9 | that account runs `execution_mode=live` | `TradingAccount` |
| 10 | kill switch released, daily counters intact | `execution_control` |

`Settings.live_blocking_reasons` reports the gaps, so the API and the console say
*which* condition is missing instead of an opaque "locked".

## 3. What changed, file by file

| File | Change |
| --- | --- |
| `app/config.py` | `LIVE_ENVIRONMENTS`, `looks_like_live_host`, `live_blocking_reasons`, `live_trading_permitted`; the three hard refusals became conditional; `is_safe` and `mt5_connector_ready` updated |
| `app/safety.py` | `validate_safety` refuses an *incomplete* live config, not any live config; `safety_status` reports real values + gaps |
| `app/execution/authorisation.py` | `live_permitted` consumed from Settings; `live_allowed` needs both halves; `broker_order_capable` includes live |
| `app/accounts/service.py` | live authorisation activates when the conjunction holds |
| `app/accounts/session_service.py`, `verification.py` | `_require_live_permission` for reads; honest verification wording |
| `app/broker/mt5_account.py`, `mt5_connection.py` | live behind conjunction + account authorisation; `verify_live_environment`; symmetric mismatch refusal |
| `app/broker/ctrader_*.py` | environment-aware instead of demo-only; host/declaration must agree both ways; live overlay uses `live.ctraderapi.com` |
| `app/engines/factory.py`, `worker.py` | live adapter behind both keys; `submits_to_broker` covers demo and live |
| `app/api/routes_*.py`, `command_centre/service.py` | report `live_trading_permitted` + `live_blocking_reasons` instead of a hardcoded `False` |
| `frontend/src/**` | the console lists the missing condition instead of claiming live is impossible |
| `.env.example`, `.env.production.example` | the conjunction documented; every default still `false` |

## 4. Verification

```bash
.venv/bin/python -m pytest -q                  # whole suite, green
.venv/bin/python -m pytest tests/test_live_enablement.py -q
.venv/bin/python scripts/verify_authorisation.py   # 11/11 checks
cd frontend && npm run build                   # console compiles
```

`tests/test_live_enablement.py` proves, per broker:

* each of conditions 1–7 is load-bearing (remove one -> the app refuses to boot);
* a development/test process cannot trade live at any configuration;
* MT5 live needs `MT5_LIVE_TRADING_ENABLED` **and** `MT5_SIMULATED=false`
  **and** a recorded account authorisation, and refuses a demo payload on a live
  declaration;
* cTrader live needs the live host **and** the real orders session **and** the
  account authorisation, and refuses an environment mismatch in both directions;
* the worker submits in `demo` and `live`, never in `paper`/`disabled`;
* `/api/orders`, `/api/execute`, `/api/funding` and `/api/withdraw` still return
  `403 EXECUTION_UNAVAILABLE` even with live enabled.

## 5. Security review

* **Unchanged invariants:** no funding path; no HTTP order route; idempotent
  order ledger; durable kill switch and daily counters; encrypted credentials,
  never returned; per-account isolation; engine recovery still returns `STOPPED`.
* **New attack surface:** a deployment satisfying all seven deployment
  conditions can spend real money. Mitigations: the production gate removes
  laptops and CI; the API key is mandatory; the phrase is exact; the account must
  independently be authorised, which is revocable and audited.
* **A config cannot be armed from the database:** conditions 1–7 live in the
  process environment only (`app/runtime_config/schema.py` still has no such key).
* **A forged `Settings` is still refused by the adapters** — defence in depth,
  covered by the `model_copy` tests.

## 6. Rollback

Set `LIVE_TRADING_ENABLED=false` (or `MT5_LIVE_TRADING_ENABLED=false`, or
`CTRADER_IS_DEMO=true`) and restart: every gate fails closed immediately, engine
recovery marks live engines `STOPPED`, and no in-flight order is retried.
Reverting this milestone's commit restores the previous refusals; M8 adds no
schema change, so there is no migration to undo.

## 7. Operational notes for a live deployment

Verified by running the real `Settings` with the conjunction satisfied:

* `APP_ENV=staging|production` also requires the pre-existing hardening set:
  `API_AUTH_ENABLED` + `API_KEY`, `RATE_LIMIT_ENABLED`, `SECURITY_HEADERS_ENABLED`,
  `ALLOWED_HOSTS`, PostgreSQL (`DATABASE_URL=postgresql+psycopg://...`) and
  `CREDENTIAL_ENCRYPTION_KEY`. A live deployment therefore cannot be a laptop.
* `CTRADER_DEMO_AUTOTRADE_ENABLED=true` contradicts `EXECUTION_ENVIRONMENT=live`
  and the app refuses to boot, so turn the legacy demo driver off
  (`CTRADER_DEMO_AUTOTRADE_ENABLED=false`) for a live deployment.
* `MT5_LIVE_TRADING_ENABLED=true` additionally requires `MT5_ENVIRONMENT=live`
  and `MT5_SIMULATED=false`; `CTRADER_IS_DEMO=false` additionally requires
  `CTRADER_EXECUTION_SIMULATED=false` and a live host.
* `python scripts/verify_authorisation.py` proves both directions:
  `11/11 authorisation checks passed`.
