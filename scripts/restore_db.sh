#!/usr/bin/env bash
# Restore a MtaaGrid Auto database backup.
#
# The restore is deliberately inconvenient:
#   scripts/restore_db.sh --verify <backup>      # integrity check only
#   scripts/restore_db.sh --yes <backup>         # replace the current database
#
# Before replacing anything it writes a safety copy of the current database and
# refuses to touch a running application unless --force is given.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-$ROOT_DIR/backups}"
mode=""
force="no"
file=""
for arg in "$@"; do
  case "$arg" in
    --verify|--yes) mode="$arg" ;;
    --force) force="yes" ;;
    *) file="$arg" ;;
  esac
done

if [[ -z "$mode" || -z "$file" ]]; then
  echo "Usage: $0 --verify <backup> | --yes [--force] <backup>" >&2
  exit 2
fi
if [[ ! -f "$file" ]]; then
  echo "Backup not found: $file" >&2
  exit 2
fi

case "$file" in
  *.sql.gz)
    echo "SQL dump detected; verifying gzip stream only."
    gzip -t "$file"
    if [[ "$mode" == "--verify" ]]; then echo "OK: $file"; exit 0; fi
    echo "Restoring a PostgreSQL dump requires a running database and is not automated here." >&2
    echo "Run: gunzip -c '$file' | docker compose -f docker-compose.prod.yml exec -T db psql -U mtaagrid -d mtaagrid" >&2
    exit 3
    ;;
  *.db|*.db.gz)
    tmp="$(mktemp -d)"
    if [[ "$file" == *.gz ]]; then gunzip -c "$file" > "$tmp/restore.db"; else cp "$file" "$tmp/restore.db"; fi
    python - "$tmp/restore.db" <<'PY'
import sqlite3, sys
try:
    con = sqlite3.connect(sys.argv[1])
    result = con.execute("PRAGMA integrity_check").fetchone()[0]
    tables = [row[0] for row in con.execute("select name from sqlite_master where type='table'")]
except Exception as exc:
    print(f"FAILED: {exc}", file=sys.stderr)
    raise SystemExit(1)
print("integrity:", result)
print("tables:", ", ".join(sorted(tables)))
raise SystemExit(0 if result == "ok" else 1)
PY
    if [[ "$mode" == "--verify" ]]; then echo "OK: $file"; rm -rf "$tmp"; exit 0; fi
    DATABASE_URL="${DATABASE_URL:-$(cd "$ROOT_DIR" && python -c 'from app.config import settings; print(settings.database_url)')}"
    db_path="${DATABASE_URL#sqlite:///}"; db_path="${db_path#sqlite://}"
    running="$(pgrep -f 'uvicorn app.main:app' || true)"
    if [[ -n "$running" && "$force" != "yes" ]]; then
      echo "The application appears to be running (pid $running). Stop it first or pass --force." >&2
      exit 4
    fi
    mkdir -p "$BACKUP_DIR"
    if [[ -f "$db_path" ]]; then
      pre="$BACKUP_DIR/pre-restore-$(date -u +%Y%m%dT%H%M%SZ).db"
      cp "$db_path" "$pre"
      echo "Current database saved to $pre"
    fi
    cp "$tmp/restore.db" "$db_path"
    rm -rf "$tmp"
    echo "Restored $file -> $db_path. Start the application and confirm /ready."
    ;;
  *)
    echo "Unrecognised backup format: $file" >&2
    exit 2
    ;;
esac
