# Windows MT5 bridge

Ubuntu cannot run the `MetaTrader5` package, so the trading application talks to
this service on a Windows host that runs the terminal.

**Operator guide: [`../docs/MT5_BRIDGE.md`](../docs/MT5_BRIDGE.md)** — install,
TLS, service setup, the state vocabulary and the verification checklist.

Quick start on the Windows host:

```bat
py -3.12 -m venv .venv-bridge
.venv-bridge\Scripts\pip install -r bridge\requirements.txt
copy bridge\.env.bridge.example bridge\.env.bridge   &&  notepad bridge\.env.bridge
.venv-bridge\Scripts\python -m bridge.mt5_bridge
```

Then on Ubuntu, in `.env`:

```env
MT5_SIMULATED=false
MT5_BRIDGE_URL=http://<windows-host>:8765
MT5_BRIDGE_TOKEN=<the same token>
```

Layout:

```
bridge/
  mt5_bridge/settings.py   environment, allowlist, start-up checks
  mt5_bridge/terminal.py   every MetaTrader5 call, validation and demo guard
  mt5_bridge/app.py        authenticated HTTP surface
  mt5_bridge/server.py     uvicorn runner (python -m bridge.mt5_bridge)
  .env.bridge.example      the configuration template
  requirements.txt         bridge-host dependencies
```

Tests run on Linux: `python -m pytest tests/test_mt5_bridge.py` (a fake
`MetaTrader5` module stands in for the terminal).
