#!/usr/bin/env python3
"""Create or maintain a MtaaGrid Auto user from the command line.

There are no default credentials anywhere in this project, so the first operator
is created here, on the host, by someone with shell access and the database.

Usage::

    python scripts/create_user.py --email ops@example.com --role admin --ask
    python scripts/create_user.py --list
    python scripts/create_user.py --email ops@example.com --role operator --reset --ask
    python scripts/create_user.py --email ops@example.com --disable

``--ask`` reads the password from a prompt (no echo) or from stdin, so it never
appears in shell history or in a process listing.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # allow running from anywhere
    sys.path.insert(0, str(ROOT))


def _read_password() -> str:
    if sys.stdin.isatty():
        first = getpass.getpass("Password: ")
        second = getpass.getpass("Repeat: ")
        if first != second:
            print("The passwords do not match.", file=sys.stderr)
            raise SystemExit(2)
        return first
    return sys.stdin.readline().strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", help="the user's email address")
    parser.add_argument("--role", default="operator", help="viewer | operator | admin")
    parser.add_argument("--name", default="", help="display name")
    parser.add_argument("--ask", action="store_true", help="prompt for the password")
    parser.add_argument("--reset", action="store_true", help="replace the password")
    parser.add_argument("--disable", action="store_true", help="disable the account")
    parser.add_argument("--enable", action="store_true", help="re-enable the account")
    parser.add_argument("--list", action="store_true", help="list users")
    args = parser.parse_args()

    from app.auth.service import ROLES, AuthError, AuthService
    from app.config import settings

    service = AuthService()
    if args.list:
        users = service.list_users()
        if not users:
            print("No users exist. Create one with --email ... --ask")
            return 1
        print(f"{'email':<34} {'role':<9} {'active':<6} last login")
        for user in users:
            print(
                f"{user['email']:<34} {user['role']:<9} "
                f"{'yes' if user['is_active'] else 'no':<6} "
                f"{user['last_login_at'] or 'never'}"
            )
        return 0

    if not args.email:
        parser.error("--email is required unless --list is used")

    service = AuthService()
    try:
        if args.disable or args.enable:
            found = [u for u in service.list_users() if u["email"] == args.email.lower()]
            if not found:
                print(f"No user {args.email}", file=sys.stderr)
                return 1
            service.set_active(found[0]["id"], args.enable)
            print(f"{args.email}: {'enabled' if args.enable else 'disabled'}")
            return 0

        if args.reset:
            found = [u for u in service.list_users() if u["email"] == args.email.lower()]
            if not found:
                print(f"No user {args.email}", file=sys.stderr)
                return 1
            password = _read_password() if args.ask else sys.stdin.readline().strip()
            service.set_password(found[0]["id"], password)
            print(f"{args.email}: password replaced and all sessions revoked")
            return 0

        if args.role not in ROLES:
            print(f"role must be one of {ROLES}", file=sys.stderr)
            return 2
        password = _read_password() if args.ask else sys.stdin.readline().strip()
        created = service.create_user(
            args.email, password, role=args.role, display_name=args.name
        )
        print(
            f"created {created['email']} (role {created['role']}, id {created['id']}) "
            f"in scope {created['owner_scope']}"
        )
        print(
            "Users take effect when AUTH_USERS_ENABLED=true and AUTH_JWT_SECRET is set; "
            "the deployment API key keeps working either way."
        )
        if not settings.auth_users_enabled:
            print("NOTE: AUTH_USERS_ENABLED is currently false, so login will be refused.")
        return 0
    except AuthError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
