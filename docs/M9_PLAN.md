# M9 — Broker enablement (AM-2): MT5 on, cTrader on

**Status:** complete · 2026-12-06
**Amends:** `docs/CONSTITUTION.md` Article 1.5/1.10/1.11, Article 4.4 (Amendment AM-2)
**Companion:** `docs/WHITEPAPER.md` §6/§8 · `docs/M8_PLAN.md` · `docs/SAFETY.md` · `docs/EXECUTION.md` · `docs/mt5/SECURITY.md`

---

## 1. Why

M8 (AM-1) made live trading *representable*: the ten-condition conjunction, the
production gate and the per-account authorisation all existed and were tested.
It was still not possible to run a production deployment with either broker
actually **on**, because four adapter-level refusals remained:

| # | Where | What it refused |
| --- | --- | --- |
| 1 | `bridge/mt5_bridge/accounts.py`, `terminal.py` | `environment="live"` in the session request, and every trade on a non-demo terminal. The Windows gateway — the only MT5 transport this Linux backend has — could not carry a live account at all |
| 2 | `app/broker/mt5_connection.py` | Any `MT5_ENVIRONMENT` other than `demo`, and `MT5_LIVE_TRADING_ENABLED` outright, so `/api/mt5` live sessions were dead code |
| 3 | `app/broker/ctrader.py` | A live cTrader declaration ("live accounts are outside the safety scope"), so a live account could not read its own trendbars |
| 4 | `app/config.py` | `TRADING_MODE=live`, and the signal-to-order driver on a live account ("is demo-only; a live account is refused by this build") |

AM-2 replaces *"this build only does demo"* with *"this build can do both, and the
conjunction decides"*. Locked is not a safety property; it is a missing feature
the operator cannot override even after making every decision deliberately.

## 2. What "on" now means, per broker

| Broker | demo | live | Safety that still applies |
| --- | --- | --- | --- |
| **MT5** (Windows gateway) | `MT5_ENABLED=true`, `MT5_ENVIRONMENT=demo` | additionally `MT5_LIVE_TRADING_ENABLED=true`, `MT5_SIMULATED=false`, the AM-1 conjunction, the account's recorded authorisation, **and** `MT5_BRIDGE_ALLOW_LIVE=true` on the Windows host | environment verified in both directions by the terminal before every order; per-account session; idempotent ledger |
| **cTrader** (Open API) | `CTRADER_IS_DEMO=true`, demo host | `CTRADER_IS_DEMO=false`, `CTRADER_EXECUTION_SIMULATED=false`, live host, the conjunction, the account's recorded authorisation | host/declaration agreement in both directions; orders scope approval; per-account session |

`TRADING_MODE=live` is now a legal *label*, and it refuses to boot unless every
live condition holds — the label may never outrun the fact.


## 3. What changed, file by file

| File | Change |
| --- | --- |
| `app/config.py` | `ALLOWED_TRADING_MODES` gains `live`; `TRADING_MODE=live` requires the conjunction; `analysis_mode_label` keeps simulated records labelled `paper`; the autotrader driver follows the account's environment instead of a demo-only rule; `CTRADER_AUTOTRADE_ENABLED` is the honest alias of `CTRADER_DEMO_AUTOTRADE_ENABLED` |
| `app/broker/mt5_connection.py` | tenth state `LIVE_VERIFIED`; `MT5Link.environment/verified_live/verified`; `refusal()` opens `live` behind `MT5_LIVE_TRADING_ENABLED` + the conjunction; `connect()` passes the declared environment and verifies with `verify_live_environment`; a live heartbeat demotes an account that turns into a demo (and vice versa) |
| `app/broker/mt5_account.py`, `app/broker/mt5_gateway.py` | the per-account session request carries `environment` and a truthful `live_authorised` claim derived from the account record |
| `app/broker/mt5.py` | a verified live account is *healthy* when the deployment declared and permits live; an unpermitted live account is still `live_account_refused` |
| `app/broker/ctrader.py` | the read-only provider accepts a live declaration when the host agrees (reads place no order); a forged mismatch still fails closed |
| `app/execution/authorisation.py` | `permits_broker("ctrader")` accepts a live account when `live_allowed` |
| `bridge/mt5_bridge/settings.py` | `MT5_BRIDGE_ALLOW_LIVE` (default `false`), `mt5_bridge_account_environment` |
| `bridge/mt5_bridge/accounts.py` | live session requests are accepted when the gateway allows them, must claim an authorisation, and carry the declaration to the terminal |
| `bridge/mt5_bridge/terminal.py` | environment verification is symmetric: demo declaration ⇒ demo account, live declaration ⇒ real account, and only when this host allows live |
| `bridge/mt5_bridge/{app,worker,manager}.py` | the claim and the declaration survive the HTTP layer and the child-process boundary |
| `app/api/routes_mt5.py` | session start reports the real link state; `/status` reports `live_trading_permitted`, `live_permitted` and `live_blocking_reasons` |
| `frontend/src/**` | the MT5 panel shows `LIVE: PERMITTED/LOCKED` from the server (not a hardcoded `DISABLED`); the cTrader panel shows the declaration instead of "demo only" |
| `scripts/verify_ctrader.py` | verifies a live declaration (host agreement) instead of refusing it |
| `.env.example`, `.env.production.example` | every new switch documented, every default still `false` |

## 4. Verification

```bash
.venv/bin/python -m pytest -q                       # whole suite, green
.venv/bin/python -m pytest tests/test_live_brokers.py -q
.venv/bin/python scripts/verify_authorisation.py    # 11/11 checks
cd frontend && npm run build                        # console compiles
```

`tests/test_live_brokers.py` proves:

* `TRADING_MODE=live` boots only with the full conjunction, and a simulated
  record is still labelled `paper` on a live deployment;
* MT5 live sessions are permitted by the conjunction, still need
  `MT5_LIVE_TRADING_ENABLED`, and reach `LIVE_VERIFIED` — with a demo payload on
  a live declaration refused (and the mirror case);
* cTrader reads work on a live declaration, refuse a host/declaration mismatch,
  and the autotrader driver runs live under the conjunction;
* a live session request is refused unless the gateway's own
  `MT5_BRIDGE_ALLOW_LIVE` is on **and** it claims an authorisation, and the
  terminal refuses a demo account on a live declaration and a live account on a
  demo one.

## 5. Security review

* **Unchanged invariants:** ten-condition conjunction in one property;
  development/test cannot trade live; no HTTP order route; no funding path;
  idempotent order ledger; durable kill switch; per-account authorisation;
  encrypted credentials never returned; simulated money labelled; a restart
  never re-arms trading.
* **New attack surface:** a live MT5 order now needs a switch on a *second* host
  (`MT5_BRIDGE_ALLOW_LIVE`). That widens what is possible and narrows what one
  compromised host can do: the Ubuntu deployment holds the account record and
  the conjunction, the Windows host holds the terminal permission, and neither
  alone can submit a real order.
* **A gateway cannot grant an authorisation.** `live_authorised` is a *claim* the
  gateway can only refuse to honour; it never reads the database (Article 1.9).
* **Reads are widened deliberately** (Art. 1.11): a live market-data read no
  longer requires the money conjunction, because it places no order — but the
  host and declaration must still agree, and a read is never an execution
  authorisation.

## 6. Rollback

Set `MT5_BRIDGE_ALLOW_LIVE=false` on the Windows host (MT5 live closes),
`CTRADER_IS_DEMO=true` (cTrader live closes) and `TRADING_MODE=paper`; restart.
No schema changed in M9, so there is no migration to undo, and no in-flight order
is retried.

## 7. Operational notes

* An MT5 live deployment needs **both** hosts configured: the Ubuntu side
  (`LIVE_TRADING_ENABLED`, `EXECUTION_LAYER_ENABLED`, `EXECUTION_ENVIRONMENT=live`,
  the phrase, `MT5_LIVE_TRADING_ENABLED`, `MT5_SIMULATED=false`,
  `MT5_ENVIRONMENT=live`) and the Windows side (`MT5_BRIDGE_ALLOW_LIVE=true` in
  `.env.bridge`).
* `CTRADER_IS_DEMO=false` also requires `CTRADER_EXECUTION_SIMULATED=false` and a
  live host; turn `CTRADER_AUTOTRADE_ENABLED` (or the legacy
  `CTRADER_DEMO_AUTOTRADE_ENABLED`) on only after the conjunction holds.
* Live authorisation is still per account, revocable, and recorded with an actor
  and a timestamp. Nothing in M9 infers it.

