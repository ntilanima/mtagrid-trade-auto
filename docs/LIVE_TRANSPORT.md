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
   kill switch.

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

## What remains true after either path

The browser cannot authorise an order and neither can this script. A live order
still needs that account's recorded authorisation, `execution_mode=live`, a
released kill switch and intact daily counters — and the risk gate sizes it from
the broker's own facts. Nothing here weakens those, and `--force` does not exist.
