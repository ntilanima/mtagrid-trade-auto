#!/usr/bin/env bash
# Operator health check: liveness, readiness, kill switch and safety posture.
#
# Usage: scripts/healthcheck.sh [base_url]
# Exit codes: 0 healthy, 1 degraded/unreachable, 2 live trading authorised (never expected).
set -uo pipefail

BASE="${1:-http://127.0.0.1:8000}"
API_KEY="${MTAAGRID_API_KEY:-}"
AUTH=()
if [[ -n "$API_KEY" ]]; then AUTH=(-H "X-API-Key: $API_KEY"); fi

fetch() { curl -fsS --max-time 10 "${AUTH[@]}" "$BASE$1"; }

status=0
if fetch /livez >/dev/null; then echo "liveness:  OK"; else echo "liveness:  FAIL ($BASE/livez)"; exit 1; fi

if body="$(fetch /ready)"; then
  echo "readiness: OK"
  echo "$body" | python -c 'import json,sys; d=json.load(sys.stdin); print("  checks:", {k: v["ok"] for k, v in d["checks"].items()})'
else
  echo "readiness: DEGRADED"; status=1
fi

if body="$(fetch /api/status 2>/dev/null)"; then
  printf '%s' "$body" | python -c '
import json, sys
raw = sys.stdin.read()
try:
    d = json.loads(raw)
except Exception:
    print("  status: could not parse the response")
    raise SystemExit(1)
kill = d.get("kill_switch", {})
live = d.get("live_trading", {})
market = d.get("market_data", {})
provider = market.get("provider") or {}
print("  environment:", d.get("environment"), "| mode:", d.get("trading_mode"))
print("  kill switch:", "ENGAGED" if kill.get("halted") else "released")
print("  live trading:", "AUTHORISED" if live.get("authorised") else "locked")
print("  market data:", provider.get("name"), "| fresh:", market.get("fresh"),
      "| synthetic:", market.get("synthetic"))
raise SystemExit(2 if live.get("authorised") else 0)
'
  live_rc=$?
  if [[ $live_rc -eq 2 ]]; then echo "LIVE TRADING IS AUTHORISED - this is not the expected posture"; exit 2; fi
  if [[ $live_rc -ne 0 ]]; then status=1; fi
else
  echo "status:    UNAVAILABLE (authenticate with MTAAGRID_API_KEY if the API requires it)"
  status=1
fi

exit $status
