#!/usr/bin/env python3
"""Apply the monitoring-event retention ceiling.

Two limits, because either alone is wrong: a quiet month must not pin rows forever,
and a noisy hour must not fill the disk before the day limit bites.

Usage::

    python scripts/prune_notifications.py                    # 30 days / 5000 rows
    python scripts/prune_notifications.py --days 14 --max 2000
    python scripts/prune_notifications.py --dry-run          # report, change nothing
    python scripts/prune_notifications.py --report           # counts only

Safe to schedule: it deletes monitoring rows only — never a trade, a signal, an
account or an audit record.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30, help="keep rows newer than this")
    parser.add_argument("--max", type=int, default=5000, help="keep at most this many rows")
    parser.add_argument("--dry-run", action="store_true", help="report what would go")
    parser.add_argument("--report", action="store_true", help="counts only, no deletion")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    from app.db.database import SessionLocal
    from app.observability import store

    if args.report or args.dry_run:
        with SessionLocal() as session:
            from sqlalchemy import func, select

            from app.db.models import NotificationEvent

            total = int(
                session.execute(
                    select(func.count()).select_from(NotificationEvent)
                ).scalar()
                or 0
            )
        payload = {
            "total": total,
            "keep_days": args.days,
            "keep_max": args.max,
            "would_remove_overflow": max(0, total - max(1, args.max)),
            "dry_run": bool(args.dry_run),
            "report_only": bool(args.report),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"events stored:      {total}")
            print(f"retention ceiling:  {args.max} rows / {args.days} days")
            print(f"overflow right now: {payload['would_remove_overflow']}")
            if args.dry_run:
                print("dry run: nothing was deleted")
        return 0

    removed = store.prune(keep_days=args.days, keep_max=args.max)
    if args.json:
        print(json.dumps(removed, indent=2))
    else:
        print(
            f"removed {removed['removed_expired']} expired and "
            f"{removed['removed_overflow']} overflow event(s); "
            f"ceiling {removed['keep_max']} rows / {removed['keep_days']} days"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
