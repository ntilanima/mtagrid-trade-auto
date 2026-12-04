# Connecting an EGM Securities demo account

**Nothing in this page has been executed against EGM Securities.** No EGM server
name, login or balance is recorded here, because inventing one would be worse
than leaving the step to the operator. Fill in the real values from your terminal.

---

## 1. Create the demo account in the terminal

1. Open MT5 → **File → Open an Account**.
2. Search for **EGM Securities**.
3. Choose the **demo** server (not the live one).
4. Create the demo account, note the **login**, the **password** and the exact
   **server string** the terminal shows (it often looks like
   `EGM Securities-Demo` or similar — copy it, do not retype it).
5. Confirm prices are ticking. A terminal with no ticks will connect and then
   return empty market data, which looks like a connector bug and is not one.

---

## 2. Register the account in MtaaGrid Auto

Settings → **Account registry** → *New account*:

| Field | Value |
|---|---|
| Name | anything you recognise, e.g. `EGM demo 1` |
| Broker | `mt5` |
| Environment | `demo` |
| Account number | the login (stored masked) |
| Currency | from the terminal |
| Symbols | e.g. `EURUSD,GBPUSD` — used for sizing and discovery |

Then **Credentials** → store `login`, `password`, `server`. They are encrypted
with the Fernet key in `CREDENTIAL_ENCRYPTION_KEY` and are never returned by any
API response; the console only shows which fields are present plus a masked hint.

> If `CREDENTIAL_ENCRYPTION_KEY` is missing the platform refuses to store
> anything. Generate one with
> `python -m app.credentials.cipher --generate` and put it in `.env`.

---

## 3. Switch the connector on — deliberately

```env
MT5_ENABLED=true
MT5_ENVIRONMENT=demo
MT5_LIVE_TRADING_ENABLED=false
MT5_SIMULATED=false
MT5_BRIDGE_URL=http://127.0.0.1:8765
MT5_BRIDGE_TOKEN=<the token the gateway host uses>
```

`MT5_ENVIRONMENT` must be the literal string `demo`. `unset` opens nothing;
`live` is refused by the connector, by the routes, by the adapter and by the
bridge — four independent refusals.

---

## 4. The evidence step

```bash
python scripts/verify_mt5_account.py --list
python scripts/verify_mt5_account.py --account <uuid> --symbol EURUSD --timeframe H1
```

Expected, on a healthy demo account:

```
state     DEMO_VERIFIED login=****2345 server=EGM Securities-Demo
money     balance=... equity=... used=... free=...
book      positions=0 pending=0 symbols=...
tick      EURUSD bid=... ask=... time=...
candles   5 bar(s) at H1

No order was sent. This script only authenticates and reads.
ALL CHECKS PASSED
```

The script exits `0` only if every check passed, `1` on any refusal or failure
and `2` if the account is not an MT5 account. It never places, amends, closes or
cancels anything.

---

## 5. The same thing over HTTP

```bash
curl -s localhost:8000/api/mt5/status | python -m json.tool
curl -s -X POST localhost:8000/api/mt5/sessions \
  -H 'content-type: application/json' \
  -d '{"account_id":"<uuid>"}' | python -m json.tool
curl -s localhost:8000/api/mt5/accounts/<uuid>/account | python -m json.tool
curl -s "localhost:8000/api/mt5/accounts/<uuid>/market-data/EURUSD?timeframe=H1&count=50"
curl -s localhost:8000/api/mt5/accounts/<uuid>/positions
curl -s localhost:8000/api/mt5/accounts/<uuid>/pending
curl -s "localhost:8000/api/mt5/accounts/<uuid>/history?days=7"
curl -s -X DELETE localhost:8000/api/mt5/sessions/<uuid>
```

If `MT5_ENABLED` is false, `POST /api/mt5/sessions` answers `403` with
`code: MT5_ENVIRONMENT_REFUSED` and no terminal is contacted.

---

## 6. What "connected" is allowed to mean

A session is reported as connected only in `DEMO_VERIFIED`, which requires an
explicit demo classification from the bridge. A bridge that answers with balance
and equity but no `is_demo` field yields `ACCOUNT_UNVERIFIED` and a refusal —
that is the intended behaviour, not a bug to work around.
