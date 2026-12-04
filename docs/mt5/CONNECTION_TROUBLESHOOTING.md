# MT5 connection troubleshooting

Every row below is a state this codebase can actually report
(`app/broker/mt5_connection.py`), the most likely cause, and the check that
distinguishes it from the alternatives.

| State | Usual cause | Check | Fix |
|---|---|---|---|
| `DISCONNECTED` | Nothing open. The default, not an error. | `GET /api/mt5/status` → `links: []` | `POST /api/mt5/sessions` |
| `CONNECTING` | A session is being opened. If it never leaves, the gateway is hanging. | `time` the request; compare with `MT5_CONNECTION_TIMEOUT` | Raise `MT5_CONNECTION_TIMEOUT`, or fix the gateway |
| `CONNECTED` | The gateway answered but the account is unclassified. **Reads are refused in this state.** | Ask the gateway `GET /accounts/{id}/account` and look for `is_demo` | Make the bridge report `is_demo`; it is required |
| `AUTHENTICATION_FAILED` | Wrong login/password, expired demo account, or the terminal is logged into a different account | `wine ... mt5.initialize(login=..., password=..., server=...)` by hand | Correct the stored credentials in Account registry |
| `BROKER_UNAVAILABLE` | Timeout, 5xx, or the broker is down | Gateway `/health`, then the terminal's journal | Wait; the manager backs off 2 s, 4 s, 8 s … capped at 60 s |
| `TERMINAL_UNAVAILABLE` | No terminal process, terminal crashed, or Wine exited | Gateway `/livez` answers but `/health` refuses | Start the terminal, then retry |
| `ACCOUNT_UNVERIFIED` | The account answered but did not prove it is a demo account | Look for `is_demo` / `environment` in the payload | Bridge must report it; the connector will not guess |
| `DEMO_VERIFIED` | Healthy | `verify_mt5_account.py` returns 0 | — |
| `ERROR` | Unclassified failure | Read `link.last_error` and the structured log line `mt5_connect_failed` | Investigate; treat as fatal until understood |

---

## Symptom → first question

**"It says connected but every read fails with `MT5_NOT_CONNECTED`."**
The link is not `DEMO_VERIFIED`. `client_for()` refuses anything else on purpose.

**"The bridge answers, so why `ACCOUNT_UNVERIFIED`?"**
Because balance and equity are not evidence of an environment. Add `is_demo` to
the bridge's account payload — `bridge/mt5_bridge/terminal.py` already computes
it from `mt5.account_info().trade_mode`.

**"It worked, then dropped after a few minutes."**
Check `link.history` — the last 20 transitions are kept. A repeating
`DEMO_VERIFIED → ACCOUNT_UNVERIFIED` cycle means the heartbeat is seeing a
payload without `is_demo`.

**"Retries are hammering the terminal."**
They should not be: backoff is exponential and capped at 60 s, and
`MT5_RECONNECT_ENABLED=false` makes an attempt single-shot. The values are
`2, 4, 8, 16, 32, 60`.

**"`403 EXECUTION_UNAVAILABLE` on `/api/mt5/orders`."**
Working as designed. `app/safety.py` refuses every order/execution/funding path,
and `tests/test_mt5_api.py` asserts it. Demo execution goes through an engine
with `execution_mode=demo`, not through HTTP.

**"The terminal has no ticks."**
A terminal that is connected but not receiving prices returns empty candles.
Check the terminal shows a moving price for the symbol before blaming the
connector; `market_data` returns both the tick and the candle window so the two
can be compared.

---

## Log events to search for

| Event | Emitted when |
|---|---|
| `mt5_connect_failed` | An attempt failed; carries `state` and a truncated error |
| `mt5_demo_verified` | A session reached `DEMO_VERIFIED` |
| `mt5_disconnected` | A session was closed |
| `mt5_heartbeat_failed` | The heartbeat could not read the gateway |
| `mt5_stop_session_failed` | Teardown was refused (logged at debug, never raised) |

No log line, API response or notification contains a password, a token or an
unmasked login.
