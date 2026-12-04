# Installing MT5 on Ubuntu

**Verified on this machine on 2026-12-04:** Ubuntu 25.10 (questing), x86_64,
Python 3.13.7, Wine **not installed**, `i386` foreign architecture already
enabled, 154 GB free. Nothing in this document has been executed as part of the
milestone — it is the operator's step, and every command was checked for
existence and provenance before it was written down.

---

## 1. The installer is genuine, but use the canonical host

MetaQuotes' Linux installer was compared byte for byte with the copy served from
the third-party alias that circulates in tutorials:

```
f9418ed388beba4aa9e28cc552da5e1627a6812734887c89f284d0b76c101698  mt5linux.sh  (download.mql5.com)
f9418ed388beba4aa9e28cc552da5e1627a6812734887c89f284d0b76c101698  mt5linux.sh  (download.terminal.free)
IDENTICAL BYTES
```

They are the same file, and it is MetaQuotes' own (`Copyright 2000-2026,
MetaQuotes Ltd.`). Use the canonical host anyway and check the hash:

```bash
cd ~/Downloads
curl -fsSLO https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5linux.sh
sha256sum mt5linux.sh   # f9418ed388beba4aa9e28cc552da5e1627a6812734887c89f284d0b76c101698
less mt5linux.sh
```

### What that script actually does

Read it before running it. It is not a small installer:

* `sudo apt update && sudo apt upgrade -y` — a **full system upgrade**;
* adds the **WineHQ staging** repository and keyring (on 25.10 it selects the
  `questing` branch);
* `dpkg --add-architecture i386`;
* downloads Microsoft's **WebView2** installer;
* downloads `mt5setup.exe` and runs it under Wine.

If a blanket system upgrade is not acceptable on the machine that trades, install
only Wine:

```bash
sudo dpkg --add-architecture i386
sudo mkdir -pm755 /etc/apt/keyrings
sudo wget -O - https://dl.winehq.org/wine-builds/winehq.key \
  | sudo gpg --dearmor -o /etc/apt/keyrings/winehq-archive.key -
sudo wget -NP /etc/apt/sources.list.d/ \
  https://dl.winehq.org/wine-builds/ubuntu/dists/questing/winehq-questing.sources
sudo apt update
sudo apt install --install-recommends winehq-staging
wine --version
```

Then install the terminal directly:

```bash
curl -fsSLO https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe
wine mt5setup.exe      # accept the Mono and Gecko prompts, keep the default prefix
```

---

## 2. Wine gives you a terminal, not a Python API

This is the part tutorials skip. `pip install MetaTrader5` on Linux installs a
package that cannot reach a Wine-hosted terminal: it is a Windows extension that
talks to the terminal over Windows IPC.

To have Python drive the terminal you need **Windows Python inside the same Wine
prefix** (`~/.wine/drive_c/...`), with the `MetaTrader5` wheel installed there.
That is what `mt5linux`/rpyc does, and it is exactly what this repository's
gateway (`bridge/mt5_bridge/`) already assumes: a Windows-side process that owns
the terminal and serves HTTP.

So there are three honest options:

| Option | Terminal | Python side | Works with this repo |
|---|---|---|---|
| **A. Windows VPS** | native Windows | native Windows Python | **yes, unchanged** — set `MT5_BRIDGE_URL` |
| **B. Wine prefix** | Wine | Windows Python inside the prefix | **yes, unchanged** — set `MT5_BRIDGE_URL=http://127.0.0.1:8765` |
| **C. EA bridge** | Wine or Windows | MQL5 Expert Advisor | no — MQL5 has no server sockets; the EA can only push via `WebRequest` and poll, so the request/response gateway would have to be rebuilt |

Recommendation: **B to get connected today, A for anything that trades
unattended.** C is a rewrite of the transport, not a configuration.

---

## 3. Running the gateway under Wine (option B)

Inside the prefix, using the Windows Python you installed there:

```
wine C:\Python312\python.exe -m pip install -r bridge\requirements.txt
wine C:\Python312\python.exe -m mt5_bridge.service --foreground
```

Generate the shared token once and use the same value on both sides:

```
wine C:\Python312\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

Then on Ubuntu, in `.env`:

```
MT5_ENABLED=true
MT5_ENVIRONMENT=demo
MT5_LIVE_TRADING_ENABLED=false
MT5_BRIDGE_URL=http://127.0.0.1:8765
MT5_BRIDGE_TOKEN=<the value you just generated>
MT5_SIMULATED=false
```

---

## 4. Verify the terminal is visible

```bash
curl -s -H "Authorization: Bearer $MT5_BRIDGE_TOKEN" http://127.0.0.1:8765/livez
curl -s -H "Authorization: Bearer $MT5_BRIDGE_TOKEN" http://127.0.0.1:8765/health
```

`/livez` needs no token and proves the service is up. `/health` proves the
service can see a terminal. If `/livez` answers and `/health` refuses, the
terminal is the problem — see
[`CONNECTION_TROUBLESHOOTING.md`](CONNECTION_TROUBLESHOOTING.md).

---

## 5. Reasons not to run this on 25.10 forever

Ubuntu 25.10 is an interim release: nine months of support, frequent WineHQ
churn. A machine that trades unattended belongs on an LTS release (24.04) or on
the Windows VPS in option A. This is a note about operational risk, not a
blocker for a first demo connection.
