#!/usr/bin/env bash
# Operator health check: liveness, readiness, kill switch and safety posture.
#
# Usage: scripts/healthcheck.sh [base_url]
# Exit codes: 0 healthy, 1 degraded/unreachable or a secrets-hygiene finding,
#             2 live trading authorised (never expected).
#
# The secrets-hygiene line runs first and locally: every rewrite of the
# environment file leaves a full copy (tokens included) under backups/, so the
# operator is told about it on the same page as the kill switch rather than
# discovering it at audit time. It reports; it never shreds — pruning is a
# deliberate `scripts/prune_env_backups.py --apply`.
set -uo pipefail

BASE="${1:-http://127.0.0.1:8000}"
API_KEY="${MTAAGRID_API_KEY:-}"
AUTH=()
if [[ -n "$API_KEY" ]]; then AUTH=(-H "X-API-Key: $API_KEY"); fi

fetch() { curl -fsS --max-time 10 "${AUTH[@]}" "$BASE$1"; }

status=0

# --- local: plaintext environment snapshots -------------------------------
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${MTAAGRID_PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
  if [[ -x "$HERE/../.venv/bin/python" ]]; then PYTHON_BIN="$HERE/../.venv/bin/python"; else PYTHON_BIN=python3; fi
fi
if [[ -f "$HERE/prune_env_backups.py" ]]; then
  # JSON, not prose: "nothing to prune" and "nothing exists" are different
  # facts, and the operator should see the count either way.
  secrets_json="$("$PYTHON_BIN" "$HERE/prune_env_backups.py" --check --json 2>&1)"
  secrets_rc=$?
  secrets_summary="$("$PYTHON_BIN" - "$secrets_json" <<'PY' 2>/dev/null
import json, sys
try:
    report = json.loads(sys.argv[1])
except Exception:
    raise SystemExit(1)
pending = report.get("selected", [])
kept = report.get("kept", [])
print(
    f"{report.get('found', 0)} snapshot(s) under backups/ | "
    f"{len(pending)} pending prune | {len(kept)} kept for rollback"
)
for path in pending:
    print("  " + path)
PY
)"
  case $secrets_rc in
    0)
      echo "secrets:   OK (${secrets_summary%%$'\n'*})"
      ;;
    1)
      echo "secrets:   REVIEW (run scripts/prune_env_backups.py --apply)"
      printf '%s\n' "$secrets_summary" | sed -n '1,12p' | sed 's/^/  /'
      status=1
      ;;
    *)
      echo "secrets:   UNKNOWN (the check could not run: exit $secrets_rc)"
      printf '%s\n' "$secrets_summary" | sed -n '1,6p' | sed 's/^/  /'
      status=1
      ;;
  esac
fi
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
