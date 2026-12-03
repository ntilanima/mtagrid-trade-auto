#!/usr/bin/env bash
# Back up the MtaaGrid Auto database.
#
# Usage:
#   scripts/backup_db.sh                 # auto-detect (PostgreSQL via docker compose, else SQLite)
#   DATABASE_URL=sqlite:///./x.db scripts/backup_db.sh
#   BACKUP_DIR=/srv/backups scripts/backup_db.sh
#
# Read-only with respect to the application database: it never writes to it and
# never deletes an existing backup.  Old backups are left for the operator to
# prune (see docs/OPERATIONS_RUNBOOK.md).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-$ROOT_DIR/backups}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DATABASE_URL="${DATABASE_URL:-$(cd "$ROOT_DIR" && python -c 'from app.config import settings; print(settings.database_url)' 2>/dev/null || true)}"

mkdir -p "$BACKUP_DIR"

if [[ "$DATABASE_URL" == postgresql* || "$DATABASE_URL" == postgres* ]]; then
  : "${POSTGRES_USER:=mtaagrid}"
  : "${POSTGRES_DB:=mtaagrid}"
  target="$BACKUP_DIR/mtaagrid-$STAMP.sql.gz"
  echo "Backing up PostgreSQL database '$POSTGRES_DB' to $target"
  docker compose -f "$ROOT_DIR/docker-compose.prod.yml" exec -T db \
    pg_dump --no-owner --no-privileges -U "$POSTGRES_USER" "$POSTGRES_DB" | gzip -9 > "$target"
else
  db_path="${DATABASE_URL#sqlite:///}"
  db_path="${db_path#sqlite://}"
  if [[ -z "$db_path" || ! -f "$db_path" ]]; then
    echo "No SQLite database found at '${db_path:-<unset>}'. Set DATABASE_URL or use PostgreSQL." >&2
    exit 2
  fi
  target="$BACKUP_DIR/mtaagrid-$STAMP.db.gz"
  echo "Backing up SQLite database '$db_path' to $target"
  # sqlite3 .backup is consistent even while the application is running.
  if command -v sqlite3 >/dev/null 2>&1; then
    tmp="$(mktemp)"
    sqlite3 "$db_path" ".backup '$tmp'"
    gzip -9 -c "$tmp" > "$target"
    rm -f "$tmp"
  else
    python - "$db_path" "$target" <<'PY'
import gzip, shutil, sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
with sqlite3.connect(src) as source, gzip.open(dst, "wb") as raw:
    target = sqlite3.connect("/tmp/mtaagrid_backup_tmp.db")
    source.backup(target)
    target.close()
with open("/tmp/mtaagrid_backup_tmp.db", "rb") as handle, gzip.open(dst, "wb") as raw:
    shutil.copyfileobj(handle, raw)
PY
  fi
fi

echo "Backup complete: $target ($(du -h "$target" | cut -f1))"
echo "Verify with: scripts/restore_db.sh --verify \"$target\""
