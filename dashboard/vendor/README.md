# Vendored front-end assets

`lightweight-charts.standalone.production.js` — TradingView Lightweight Charts
v4.1.3, Apache-2.0. Vendored so the dashboard makes **no third-party request at
runtime**: the Content-Security-Policy is `script-src 'self' 'unsafe-inline'`
and a CDN would be blocked (and would be a supply-chain dependency besides).

* Source: <https://unpkg.com/lightweight-charts@4.1.3/dist/lightweight-charts.standalone.production.js>
* Retrieved: 2026-12-03
* SHA-256: `0c146b9bfbc6e5f19da1a0de876dae43023c332d5157d82f7575f9b7653ee519`
* Verify with: `sha256sum dashboard/vendor/lightweight-charts.standalone.production.js`

To upgrade: download the new version, update this file, and confirm the
dashboard still renders (`python scripts/check_dashboard.py`).
