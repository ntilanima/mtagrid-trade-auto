# The provider MT5 bridge

`bridge/mt5_provider/` is the **third MT5 transport**. It implements the same HTTP
contract as the Windows gateway (`bridge/mt5_bridge/`), so the application needs
no change: switch `MT5_BRIDGE_URL` and the per-account engines, readiness reports,
risk gate, ledger and kill switch keep working exactly as they did.

```
Ubuntu app ──HTTPS+bearer──▶ mt5_provider (this service) ──▶ ProviderClient ──▶ vendor API
             (same paths and payloads as the gateway)
```

The application still speaks `MT5_BRIDGE_URL` + `MT5_BRIDGE_TOKEN` and
`scripts/verify_mt5_gateway.py` still proves the path.

**What ships today.** The service, its semantics, and a **deterministic
simulator** (`provider.py:SimulatedProvider`) that exercises the whole contract
with no vendor, no network and no credentials. The simulator is labelled
`simulated: true` in `/health`, and the service **refuses**
`MT5_PROVIDER_ALLOW_LIVE=true` while it is in use — it cannot carry real money and
will not pretend to.

**What does not ship yet.** A real vendor client. It is one class behind the
`ProviderClient` protocol (phase P2 of `docs/MT5_PROVIDER_PLAN.md`); the vendor
questionnaire there is what decides whose client that is. With
`MT5_PROVIDER_SIMULATED=false` and no client installed, the service fails at
start-up rather than serving a simulator that looks like a broker.

---

## What is implemented, and how it is proven

| Requirement (plan §5) | Status | Proof |
| --- | --- | --- |
| R1 environment proved both ways, missing classification refused | **done** | `test_mt5_provider_service.py`: demo-vs-live both directions, unclassified refused |
| R2 live needs two keys (host switch + caller's claim) | **done** | four tests: no switch, no claim, both, live provider |
| R3 no retry on submit; timeout is `ORDER_OUTCOME_UNKNOWN` | **done** | provider `fail_on={"send": TimeoutError}` |
| R4 idempotency by `client_order_id` | **done** | replay returns the first answer; one position |
| R5 volume/stop/pending validation from provider specs | **done** | step, minimum distance, wrong side, pending side |
| R6 honest history (`null` where not published) | **done** | closed deal with `commission: null` |
| R7 reads need no order permission | **done** | session reads are GETs; no credential is stored |
| R8 no funding surface | **done** | no route and no `ProviderClient` method can fund |
| R9 secrets never leak | **done** | `/health` carries no token; identity is masked |
| R10 outage fails closed | **done** | injected `ProviderUnavailable` surfaces as an error |
| R11 the operator verifier works unchanged | **done** | `probe(...)` READY against the provider bridge |
| R12 the application is untouched | **done** | the real `MT5GatewayClient` + `MT5AccountAdapter` drive this service end to end |

Two tests are worth reading first:

* `tests/test_mt5_provider_contract.py` starts the service on a socket and drives
  it with the application's own adapter — connect, specs, quotes, candles, market
  order, replay, modify, close, pending order, cancel, history, verifier.
* `tests/test_mt5_provider_service.py` proves the money rules directly.

### A defect the harness found

While proving R12, the harness showed that `MT5AccountAdapter.pending_orders()`
read `price`/`volume`, while the gateway publishes `price_open`/`volume_current`.
Every pending MT5 order had therefore always read as **none** — an empty list that
cannot be told apart from "there are no orders". The parser now accepts both
shapes, with a regression test
(`test_pending_orders_parse_the_gateway_shape_as_well_as_the_legacy_one`).

---

## Running it

```bash
cd bridge
cp .env.provider.example .env.provider      # set MT5_PROVIDER_TOKEN
PYTHONPATH=. ../.venv/bin/python -m mt5_provider
```

Or as a service: `deploy/systemd/mtaagrid-mt5-provider.service` (unprivileged,
loopback, environment in `/etc/mtaagrid/mt5-provider.env`).

Then on the Ubuntu side, in `.env`:

```env
MT5_BRIDGE_URL=http://127.0.0.1:8790     # or https://provider-bridge.example.com
MT5_BRIDGE_TOKEN=<the same token>
MT5_ENABLED=true
MT5_SIMULATED=false
```

Verify before trusting it:

```bash
python scripts/verify_mt5_gateway.py --require-terminal
```

Against the simulator the `terminal` check passes and says **SIMULATED — not a
broker**; against a real client the same check reads "a provider transport is
reachable". `--expect-tls` applies exactly as it does to the gateway.

### What `GET /health` discloses

| Field | Meaning |
| --- | --- |
| `transport` | `"provider"` — this is not a local terminal |
| `provider` | the provider's name (`MT5_PROVIDER_NAME`) |
| `custody` | who holds the MT5 login (`MT5_PROVIDER_CUSTODY`) |
| `simulated` | whether the simulator is what is answering |
| `allow_live` | this host's half of the two-key rule |
| `transport_available` / `terminal_available` | the transport is up; there is no local terminal |

Custody is stated rather than implied: a managed provider holds the MT5 password,
and Article 4 does not allow that to be quietly different from the gateway.

---

## What a real vendor client must do (the remaining work)

Implement `ProviderClient` (`bridge/mt5_provider/provider.py`) and pass it to
`create_app(settings, client=...)`; set `MT5_PROVIDER_SIMULATED=false` and the
provider's name/custody. Nothing else changes — the gateway semantics, the
validation and the HTTP surface stay as they are.

The protocol is deliberately small and terminal-shaped:

| Method | Must return | Must not |
| --- | --- | --- |
| `start_session` / `stop_session` | identity bound for the session's life | accept a different login on a live id |
| `account` | `is_demo` (or `trade_mode`) **explicitly**, money fields or omitted | invent a balance |
| `symbols` | `volume_min/step/max`, `point`, `digits`, `trade_stops_level` | guess a specification |
| `quote` / `candles` | bid/ask/time; closed bars only | fill gaps silently |
| `positions` / `orders` / `history` | the gateway shapes (`price_open`, `volume_current`, `type` as a word) | report `0.0` for an unpublished commission |
| `send` | one submission, `retcode`-style status | retry, or resolve a timeout by guessing |
| `modify` / `close` / `cancel` | `retcode` and the ticket | accept a close above the open volume |
| `order_result` | the session's memory by `client_order_id` | lose it across a restart without history fallback |

The vendor questionnaire in `docs/MT5_PROVIDER_PLAN.md` §7 is the checklist that
decides whether a candidate can satisfy this at all (R1 and idempotency first).

## Limitations, stated plainly

* **No vendor is integrated.** Until P2 installs a real client, this transport can
  only exercise itself.
* **One URL.** The application has a single `MT5_BRIDGE_URL`; running some
  accounts on this bridge and others on a Windows gateway needs decision D3
  (per-account `gateway_url`), which is deliberately not taken.
* **No streaming.** `quote` is request/response, like the gateway; a provider that
  only streams must be adapted by the client, not by the application.
* **Article 4.5 still applies.** A real demo account must be exercised through an
  engine before this transport is called working, and the evidence recorded in
  `docs/`.

## Rollback

Point `MT5_BRIDGE_URL` back at the Windows gateway (or stop this service). Nothing
in the application changed, so there is nothing to revert there; the service holds
no durable state and no credential at rest.
