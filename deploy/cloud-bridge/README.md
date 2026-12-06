# A managed cloud bridge for MT5

The platform can reach MetaTrader 5 only through this repository's gateway
(`bridge/mt5_bridge/`), because the official `MetaTrader5` package is
Windows-only and drives an installed desktop terminal. A **managed cloud bridge**
means running *that same gateway* on a Windows instance you control in the cloud:

* no third party ever holds the MT5 password — the gateway keeps one process per
  account and stores no credential at rest (`session-start` bodies only);
* the Ubuntu application does not change: it still speaks
  `MT5_BRIDGE_URL` + `MT5_BRIDGE_TOKEN`, and everything in
  `docs/LIVE_TRANSPORT.md` still applies;
* provisioning decisions (the shared secret, the live switch, the bind address)
  are made by `python -m bridge.mt5_bridge.provision`, which is unit-tested on
  Linux — not by an installer flag nobody reviews.

**Not this**: a Linux container running MetaTrader under Wine. It is possible in
the wild, unsupported by MetaQuotes, and unverified here; shipping it as a
supported path would violate Article 4.4/4.5 (no unproven integration claims).
If you want to try Wine, treat it as an experiment on your own hardware and prove
it with `scripts/verify_mt5_gateway.py --require-terminal` before trusting it.

---

## What you need

| Item | Why |
| --- | --- |
| A cloud **Windows Server 2022** (or Windows 10/11) instance, 2 vCPU / 4 GB / 40 GB | the terminal plus one process per session (`MT5_BRIDGE_MAX_SESSIONS`, default 4) |
| A region near the broker | the terminal's round-trip is the order's latency; correctness does not depend on it |
| A DNS name (recommended) | TLS termination in front of the bridge; a bearer token over plain HTTP across a network is a secret in the clear |
| The Ubuntu host's public IP | the firewall rule admits only that host |
| A dedicated **local** Windows user with auto-logon | MetaTrader 5 needs an interactive session: it will not run as a session-0 service |

Rough cost: a small Windows cloud VM is typically USD 20–40/month depending on
region and provider (the Windows licence is included in the image). A Windows
mini-PC on your LAN works identically if you prefer capex to opex.

### One command, if you prefer

`deploy/cloud-bridge/provision.ps1` automates the host-side half of §2–§6 on the
VM (venv, secret-file ACL, firewall rule limited to the Ubuntu host's IP,
scheduled task at logon). It delegates every security decision to the provisioner
described in §4, so `-AllowLive` without `-ConfirmLive` is still refused. Dry run
first:

```powershell
.\deploy\cloud-bridge\provision.ps1 -WhatIf -ClientIp 203.0.113.10 -BehindTlsProxy
```

The manual steps below remain the authoritative path — the wrapper performs no
step you cannot see and repeat by hand.

---

## 1. Create the instance and lock the network down first

1. Create the Windows instance. **Do not** open 8765 to the internet.
2. In the cloud firewall (security group), allow inbound **only**:
   * `443` for the TLS proxy (§3), or nothing at all if you use a tunnel;
   * `3389` (RDP) **from your own IP only**, and disable it once you are done.
3. Log in over RDP and create a dedicated local user (for example `mt5svc`) with
   auto-logon. The terminal runs in that user's session.

## 2. Install the terminal and prove a login

1. Install MetaTrader 5 (the broker's download page, or the vendor installer).
2. Log into the **demo** account once, so Market Watch and history populate, then
   log out (the gateway logs in per account with the stored credentials).
3. Note the terminal path if it is not auto-detected, for example
   `C:\Program Files\MetaTrader 5\terminal64.exe`.

The gateway does **not** need the terminal to stay logged in: it calls
`initialize(login=…, password=…, server=…)` per session with the credentials the
Ubuntu side supplies. The one-time login only lets the terminal download the
symbol catalog.

## 3. Put TLS in front (recommended) or use a tunnel

**Caddy on the same VM** (automatic certificates, one config file). Install it
with the package manager you already have — `winget install CaddyServer.Caddy`,
`choco install caddy`, or the static binary from caddyserver.com:

`C:\mt5-bridge\Caddyfile`:

```
mt5.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

```powershell
caddy validate --config C:\mt5-bridge\Caddyfile
caddy start   --config C:\mt5-bridge\Caddyfile    # or install it as a service
```

The Ubuntu side then uses `MT5_BRIDGE_URL=https://mt5.example.com` and the
bridge itself binds `127.0.0.1` (§4). If you prefer no inbound port at all, a
Cloudflare Tunnel (`cloudflared`) pointed at `http://127.0.0.1:8765` works the
same way.

## 4. Provision the bridge's configuration

From the repository root on the Windows host (Python 3.12 required):

```bat
py -3.12 -m venv .venv-bridge
.venv-bridge\Scripts\pip install -r bridge\requirements.txt

REM check only — writes nothing
.venv-bridge\Scripts\python -m bridge.mt5_bridge.provision ^
    --symbols EURUSD,GBPUSD,USDJPY,USDCHF,AUDUSD,USDCAD,NZDUSD ^
    --allowed-servers "EGM Securities-Demo,EGM Securities" ^
    --behind-tls-proxy

REM write it, and print the Ubuntu-side lines exactly once
.venv-bridge\Scripts\python -m bridge.mt5_bridge.provision --apply --print-token ^
    --symbols EURUSD,GBPUSD,USDJPY,USDCHF,AUDUSD,USDCAD,NZDUSD ^
    --allowed-servers "EGM Securities-Demo,EGM Securities" ^
    --behind-tls-proxy
```

What the provisioner guarantees (each is a test in
`tests/test_mt5_bridge_provision.py`):

* a 48-character token is generated and never appears in the report or `--json`;
* re-running without `--rotate-token` **keeps** the existing token, so the Ubuntu
  side does not lose access because someone re-ran an installer;
* `MT5_BRIDGE_ALLOW_LIVE=true` is written only with **both** `--allow-live` and
  `--confirm-live` — a cloud VM is where that switch gets flipped by accident;
* `MT5_TERMINAL_PATH` must live under `MT5_BRIDGE_TERMINAL_ROOT` when that root
  is set;
* the rendered file is parsed back through the bridge's real `BridgeSettings` in
  the test suite, so a typo in an environment-variable name fails on the Linux
  test host, not at start-up here.

Restrict the secret file to the service account:

```powershell
icacls C:\mt5-bridge\bridge\.env.bridge /inheritance:r /grant:r "mt5svc:(R)" "Administrators:(F)"
```

## 5. Run it at logon, and prove it answers

MetaTrader 5 will not run in session 0, so the bridge belongs to the same
interactive user as the terminal:

```powershell
schtasks /create /tn "MT5 Bridge" /sc onlogon /ru mt5svc /rl highest ^
  /tr "C:\mt5-bridge\.venv-bridge\Scripts\python.exe -m bridge.mt5_bridge"
schtasks /run /tn "MT5 Bridge"

REM liveness only (no token needed)
curl.exe http://127.0.0.1:8765/livez
```

NSSM (as in `docs/MT5_BRIDGE.md`) is an equally valid supervisor; set its
`ObjectName` to the same interactive user rather than `LocalSystem`.

## 6. Wire it into the Ubuntu deployment and verify from there

On the Ubuntu host, in `.env` (the lines the provisioner printed):

```env
MT5_ENABLED=true
MT5_SIMULATED=false
MT5_BRIDGE_URL=https://mt5.example.com
MT5_BRIDGE_TOKEN=<the token>
```

Then prove the whole path without moving money:

```bash
python scripts/verify_mt5_gateway.py --expect-tls --require-terminal
```

It checks, read-only: TLS (or loopback), `/livez`, that `/health` returns **401
without a token** (an order surface must never answer anonymous callers), that
the token works, the session count/cap, and whether `MetaTrader5` is importable on
that host. Exit codes: `0` ready · `1` a check failed · `2` not configured.
The probe's own tests start the real bridge on a socket
(`tests/test_verify_mt5_gateway.py`), including the "gateway answers without a
token" failure it exists to catch.

Only now store the per-account MT5 credentials (`login`, `password`, `server`) in
the account registry. They travel to the gateway in the session-start body and are
never written to disk there.

## Operating it

| Task | Command |
| --- | --- |
| Health/state | `GET /health` with the bearer token; `GET /api/mt5/status` on the app side |
| Token rotation | `python -m bridge.mt5_bridge.provision --apply --rotate-token --print-token`, update Ubuntu `.env`, restart the app, then restart the bridge |
| Upgrade | `git pull` on the host, `pip install -r bridge\requirements.txt`, restart the scheduled task; the `.env.bridge` is untouched |
| Rollback | `git checkout <previous tag>`, reinstall requirements, restart |
| Live switch | `--allow-live --confirm-live` here **and** the per-account authorisation plus `execution_mode=live` on the Ubuntu side; either alone does nothing |
| Incident | stop the scheduled task — the app then reports `MT5_GATEWAY_UNREACHABLE` and every MT5 session fails closed |

## What is verified, and what is not

* **Verified on Linux, in this repository**: the provisioner's token/live/bind
  decisions, idempotent writes, the rendered file against the real
  `BridgeSettings`, and the remote probe against a live bridge socket.
* **Verified on this deployment**: `GET /api/mt5/status` names the missing
  settings (`blocking`), and an engine start without a gateway raises
  `MT5_GATEWAY_NOT_CONFIGURED`.
* **Not verified here**: no cloud VM was created for this document, and
  `provision.ps1` has not been executed on Windows in CI. Treat the PowerShell
  wrapper as a convenience; §1–§6 are the authoritative path, and each step ends
  in a check you can see.

## The settings that matter

| Setting | Cloud value | Why |
| --- | --- | --- |
| `MT5_BRIDGE_HOST` | `127.0.0.1` behind Caddy/Tunnel | the proxy is the only reachable door |
| `MT5_BRIDGE_PORT` | `8765` | keep the default unless it collides |
| `MT5_BRIDGE_ALLOWED_SERVERS` | the servers you actually use | an empty list accepts any server the caller names |
| `MT5_BRIDGE_MAX_SESSIONS` | `4` (default) | one child process per account; size the VM accordingly |
| `MT5_BRIDGE_IDLE_TTL_SECONDS` | `900` | idle sessions are reaped; the next request reconnects |
| `MT5_BRIDGE_ALLOW_LIVE` | `false` until you mean it | one of the two keys; the other is the account record |
| `MT5_BRIDGE_TERMINAL_ROOT` | `C:\mt5-bridge\terminals` (optional) | bounds which executable a session may point at |
