# Declaring a live broker transport

There are two different things people mean by "go live". Only the second is a
deployment switch, and it is the one that can be flipped into a broken state.

| | Live **account** (recommended) | Live **deployment transport** |
| --- | --- | --- |
| What changes | one registry row + its own session | `.env` (shared adapters) |
| Needs `.env` edits | **no** — each session derives its host from the account's environment | yes: `CTRADER_IS_DEMO=false` + live host, or `MT5_ENVIRONMENT=live` + `MT5_LIVE_TRADING_ENABLED=true` |
| Credentials | the account's own (encrypted, per account) | the deployment's cTrader token / the Windows gateway |
| Who else is affected | that account only | market data (`MARKET_DATA_PROVIDER=ctrader`) and every shared cTrader read |
| Tool | the console (Settings → Account registry) | `scripts/declare_live_transport.py` |

The Article 1 conjunction must already hold (`/api/status.live_trading.permitted`,
`blocking_reasons == []`). Neither path skips it; ask the server, do not assume.

## A. A live account (no deployment flag changes)

1. Settings → Account registry → **Add a trading account**: broker, environment
   `live`, exchange/currency, symbols, timeframes. The engine record is created
   with it (`STOPPED`).
2. Open the **Broker session** card for that account → **Authorisation link**.
   Approve it while signed in to the **live** cTrader account, then paste the code
   and **Exchange code**. A live account needs the risk acknowledgement on that
   exchange: it writes the first credential blob.
3. **Request authorisation** with the documented phrase. It activates only when
   the deployment permits live trading; otherwise it is recorded as `requested`.
4. **Edit this account** → execution mode `live`, enabled.
5. Engine Fleet → **Start** that engine. Conditions 8–10 are now evaluated per
   attempt: the account's authorisation, `execution_mode=live`, and the durable
   kill switch. The engine factory builds the same per-account adapter for
   `demo` and `live` (`app/engines/wiring.py`); the refusal is the conjunction and
   the account's own authorisation, never a factory that declines to look. The
   account's readiness report says whether an engine would be wired at all
   (`engine_wiring`), so a `paper` account cannot read `ready: true`.

For MT5 the same flow needs `login`/`password`/`server` stored on the account and
a Windows gateway that is reachable and itself allows live
(`MT5_BRIDGE_ALLOW_LIVE=true`, terminal logged into the live account) — see
`docs/MT5_BRIDGE.md`.

## B. A live deployment transport (the switch this repo automates)

```bash
python scripts/declare_live_transport.py                      # report both brokers, no writes
python scripts/declare_live_transport.py --broker ctrader --probe
python scripts/declare_live_transport.py --broker ctrader --probe --apply
python scripts/declare_live_transport.py --broker ctrader --revert
```

What it enforces:

* the conjunction (`live_trading_permitted`), or nothing else matters;
* cTrader: execution switch, API approval, credentials present, a numeric
  account id, an unexpired token, **and `--probe`** — a read-only live session
  that proves the stored token really is a live token. A demo token authenticates
  against the demo host and is rejected by the live one (observed:
  `CTraderProtocolError: Unexpected cTrader payload type 2142`), which is exactly
  why the probe is mandatory: the same credentials serve market data, so a wrong
  declaration replaces a working feed with an authentication failure;
* MT5: connector on, `MT5_BRIDGE_URL` **and** `MT5_BRIDGE_TOKEN` present, and with
  `--probe` a gateway health read.

`--apply` exits non-zero and writes **nothing** if any blocker remains; there is no
`--force`. Every write is preceded by a timestamped copy under
`backups/<timestamp>/.env.live-<broker>` (or `.env.revert-<broker>`), so
`--revert` and a restore are both one step. Restart the process (or
`touch app/main.py`) for a declaration to take effect, then run the suite.

## C. The MT5 bridge endpoint, from the console (admin)

`Settings → MT5 transport` reads `MT5_BRIDGE_URL` / `MT5_BRIDGE_TOKEN` and can
change them. It is a **process** setting, so the endpoint never pretends the change
is live:

1. the default action is a **check** — it validates and shows the exact redacted
   change, and writes nothing;
2. `apply` writes the deployment's environment file (`DEPLOYMENT_ENV_FILE`,
   default `.env`), keeping a timestamped backup under `backups/`;
3. the answer carries `restart_required: true`; a running engine keeps the
   endpoint it started with until it is restarted.

Blockers, never warnings: a non-`http(s)` scheme; credentials, a query or a
fragment in the URL; plain `http` to a *public* host (the bearer token would be on
the wire); a token shorter than 16 characters; an environment file this process
cannot write. Setting a URL also writes `MT5_SIMULATED=false` — otherwise the
legacy adapter would keep using the simulator while the console claimed a gateway.

Authority: **admin only**. The API key counts as admin (machine authority); a user
token must carry the `admin` role. An `operator` may change runtime settings, not
the transport — this decides the endpoint every order is sent to. Every attempt,
refused or applied, is written to `settings_audit` (`source: deployment-api`) with
a 12-character token fingerprint and never the token itself.

| Where | Can it write? | Why |
| --- | --- | --- |
| Source install (`DEPLOYMENT_ENV_FILE=.env`) | yes | the file is the one a restart reads |
| systemd on the host | yes, if the unit's user owns the file | |
| **production compose** | **no** — and it says so | the app runs `read_only: true` and `.env.production` is injected by `env_file:`, not mounted. The panel shows `writable: false` and points at §B / the CLI |

To enable it in compose, mount the env file writable and set
`DEPLOYMENT_ENV_FILE=/app/.env.production`; until then, use
`scripts/declare_live_transport.py` on the host (which shares the same writer and
the same backup rules).

**What a transport change never does**: it does not enable live trading, does not
touch the conjunction, a per-account authorisation or the kill switch, and cannot
place an order. It changes *where* an order would go, not *whether* one may exist.

---

## What remains true after either path

The browser cannot authorise an order and neither can this script. A live order
still needs that account's recorded authorisation, `execution_mode=live`, a
released kill switch and intact daily counters — and the risk gate sizes it from
the broker's own facts. Nothing here weakens those, and `--force` does not exist.
