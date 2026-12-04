#!/usr/bin/env bash
# Read-only host audit for the MtaaGrid Auto deployment target.
#
# This script ANSWERS QUESTIONS. It does not answer them by changing anything:
# no installs, no directory creation, no container start/stop, no firewall or DNS
# changes, no service restarts, no writes outside /tmp.
#
# Usage:
#   bash scripts/audit_host.sh                  # human-readable
#   bash scripts/audit_host.sh --json           # one JSON object on stdout
#   bash scripts/audit_host.sh --priority       # the rules for this host
#
# Anything the script cannot determine is printed as "unknown", never guessed.
set -uo pipefail

MODE="text"
for arg in "$@"; do
  case "$arg" in
    --json) MODE="json" ;;
    --priority) MODE="priority" ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

have() { command -v "$1" >/dev/null 2>&1; }
say() { if [ "$MODE" != "json" ]; then printf '%s\n' "$*"; fi; }
section() { say ""; say "== $* =="; }

# --- collection (read-only) -------------------------------------------------
OS_NAME="$( (. /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-unknown}") || echo unknown )"
KERNEL="$(uname -r 2>/dev/null || echo unknown)"
ARCH="$(uname -m 2>/dev/null || echo unknown)"
CPUS="$(nproc 2>/dev/null || echo unknown)"
MEM_TOTAL="$(awk '/MemTotal/ {printf "%.1f GiB", $2/1048576}' /proc/meminfo 2>/dev/null || echo unknown)"
MEM_AVAIL="$(awk '/MemAvailable/ {printf "%.1f GiB", $2/1048576}' /proc/meminfo 2>/dev/null || echo unknown)"
SWAP_TOTAL="$(awk '/SwapTotal/ {printf "%.1f GiB", $2/1048576}' /proc/meminfo 2>/dev/null || echo unknown)"
DISK_ROOT="$(df -h / 2>/dev/null | awk 'NR==2 {print $2" total, "$4" free, "$5" used"}')"
LOADAVG="$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null || echo unknown)"
UPTIME_DAYS="$(awk '{printf "%.1f", $1/86400}' /proc/uptime 2>/dev/null || echo unknown)"

DOCKER_VER="$(have docker && docker --version 2>/dev/null || echo "not installed")"
COMPOSE_VER="$(have docker && docker compose version --short 2>/dev/null || echo "not available")"
PROJECTS="$(have docker && docker compose ls --format '{{.Name}}|{{.Status}}' 2>/dev/null || echo unknown)"
CONTAINERS="$(have docker && docker ps --format '{{.Names}}|{{.Image}}|{{.Status}}|{{.Ports}}' 2>/dev/null || echo unknown)"
ALL_CONTAINERS="$(have docker && docker ps -a --format '{{.Names}}|{{.Status}}' 2>/dev/null | head -40 || echo unknown)"
NETWORKS="$(have docker && docker network ls --format '{{.Name}}|{{.Driver}}' 2>/dev/null || echo unknown)"
VOLUMES="$(have docker && docker volume ls --format '{{.Name}}' 2>/dev/null | head -40 || echo unknown)"
LISTENERS="$( (have ss && ss -tlnH 2>/dev/null) || (have netstat && netstat -tln 2>/dev/null) || echo unknown )"
PROXY="$(for unit in nginx caddy traefik apache2; do if have systemctl && systemctl is-active --quiet "$unit" 2>/dev/null; then echo "$unit:active"; fi; done; true)"
FIREWALL="$( (have ufw && ufw status 2>/dev/null | head -12) || echo "ufw not installed" )"
OPT_DIRS="$(ls -1 /opt 2>/dev/null | head -20 || echo unknown)"
BACKUPS="$(ls -1d /opt/*/backups /var/backups 2>/dev/null | head -10 || echo none)"
CRON_ROOT="$( (have crontab && crontab -l 2>/dev/null | grep -vE '^[[:space:]]*#' | head -10) || echo "none/unknown" )"

# Ports that belong to the existing MtaaGrid production stack.
MTAAGRID_PORTS="3000 3001 3002"
mtaagrid_listening=""
for port in $MTAAGRID_PORTS; do
  if printf '%s' "$LISTENERS" | grep -qE "[:.]${port}([^0-9]|$)"; then
    mtaagrid_listening="$mtaagrid_listening $port"
  fi
done

FREE_PORT=""
for candidate in 8010 8011 8012; do
  if ! printf '%s' "$LISTENERS" | grep -qE "[:.]${candidate}([^0-9]|$)"; then
    FREE_PORT="$candidate"
    break
  fi
done

# --- output -----------------------------------------------------------------
if [ "$MODE" = "priority" ]; then
  cat <<'EOF'
MtaaGrid Auto — deployment priority rules for this host

1. The MtaaGrid stack is protected. Never run `docker system prune`,
   `docker volume prune`, `docker network prune`, or `docker compose down`
   outside the forex-autobot project. Do not restart nginx without confirming the
   MtaaGrid sites still resolve.
2. Ports 3000, 3001 and 3002 belong to MtaaGrid. This deployment binds 8010 on
   loopback only; nginx terminates TLS for auto.mtaagrid.com on 443.
3. Separate Compose project (forex-autobot), network (forex-internal), volume
   (forex_pg), database (forex) and backups directory. Nothing shared.
4. If available RAM minus 20% is under ~2 GiB, do not deploy. Paper trading stays
   on the laptop until the host is resized.
5. Deploy only after this script has run and its numbers are recorded in
   docs/DEPLOYMENT.md.
EOF
  exit 0
fi

if [ "$MODE" = "json" ]; then
  export OS_NAME KERNEL ARCH CPUS MEM_TOTAL MEM_AVAIL SWAP_TOTAL DISK_ROOT \
         LOADAVG UPTIME_DAYS DOCKER_VER COMPOSE_VER PROJECTS CONTAINERS \
         ALL_CONTAINERS NETWORKS VOLUMES PROXY FIREWALL OPT_DIRS BACKUPS \
         FREE_PORT
  export MTAAGRID_LISTENING="$mtaagrid_listening"
  python3 - <<'PY'
import json
import os


def rows(key):
    value = os.environ.get(key, "")
    if value in ("", "unknown", "none"):
        return []
    return value.splitlines()


print(json.dumps({
    "os": os.environ.get("OS_NAME"),
    "kernel": os.environ.get("KERNEL"),
    "arch": os.environ.get("ARCH"),
    "cpus": os.environ.get("CPUS"),
    "memory_total": os.environ.get("MEM_TOTAL"),
    "memory_available": os.environ.get("MEM_AVAIL"),
    "swap_total": os.environ.get("SWAP_TOTAL"),
    "disk_root": os.environ.get("DISK_ROOT"),
    "loadavg": os.environ.get("LOADAVG"),
    "uptime_days": os.environ.get("UPTIME_DAYS"),
    "docker": os.environ.get("DOCKER_VER"),
    "compose": os.environ.get("COMPOSE_VER"),
    "compose_projects": rows("PROJECTS"),
    "containers": rows("CONTAINERS"),
    "all_containers": rows("ALL_CONTAINERS"),
    "networks": rows("NETWORKS"),
    "volumes": rows("VOLUMES"),
    "proxy": rows("PROXY"),
    "firewall": rows("FIREWALL"),
    "opt": rows("OPT_DIRS"),
    "backups": rows("BACKUPS"),
    "mtaagrid_ports_listening": os.environ.get("MTAAGRID_LISTENING", "").split(),
    "suggested_free_port": os.environ.get("FREE_PORT") or None,
    "changed_anything": False,
}, indent=2))
PY
  exit 0
fi

say "MtaaGrid Auto — read-only host audit ($(date -u +%Y-%m-%dT%H:%M:%SZ))"
say "Nothing was installed, started, stopped, created or modified."

section "SYSTEM"
say "os:        $OS_NAME"
say "kernel:    $KERNEL ($ARCH)"
say "cpus:      $CPUS"
say "memory:    $MEM_TOTAL total, $MEM_AVAIL available"
say "swap:      $SWAP_TOTAL"
say "disk /:    $DISK_ROOT"
say "uptime:    $UPTIME_DAYS days, load $LOADAVG"

section "DOCKER"
say "engine:    $DOCKER_VER"
say "compose:   $COMPOSE_VER"

section "COMPOSE PROJECTS"
say "${PROJECTS:-none}"
section "CONTAINERS (running)"
say "${CONTAINERS:-none}"
section "CONTAINERS (all, first 40)"
say "${ALL_CONTAINERS:-none}"
section "NETWORKS"
say "${NETWORKS:-none}"
section "VOLUMES (first 40)"
say "${VOLUMES:-none}"
section "LISTENING PORTS"
if [ "$LISTENERS" = "unknown" ]; then
  say "unknown (no ss/netstat available)"
else
  say "$LISTENERS"
fi
section "REVERSE PROXY"
say "${PROXY:-none detected}"
section "FIREWALL"
say "$FIREWALL"
section "/opt"
say "${OPT_DIRS:-unknown}"
section "BACKUPS"
say "${BACKUPS:-none found}"
section "ROOT CRONTAB"
say "$CRON_ROOT"

section "MTAAGRID PROTECTION CHECK"
say "mtaagrid ports listening:${mtaagrid_listening:- none of 3000/3001/3002}"
say "suggested free port for forex-autobot: ${FREE_PORT:-none of 8010/8011/8012}"

section "VERDICT HINT"
say "Deploy only if: available RAM minus 20% >= ~2 GiB, a free port was found,"
say "and the MtaaGrid containers were running before AND after (prove it)."
