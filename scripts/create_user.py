#!/usr/bin/env python3
"""Create or maintain a MtaaGrid Auto user from the command line.

There are no default credentials anywhere in this project, so the first operator
is created here, on the host, by someone with shell access and the database.

Usage::

    python scripts/create_user.py --email ops@example.com --role admin --ask
    python scripts/create_user.py --list
    python scripts/create_user.py --email ops@example.com --role operator --reset --ask
    python scripts/create_user.py --email ops@example.com --role operator
    python scripts/create_user.py --email ops@example.com --disable

``--role`` on an existing user **changes that user's role** (for example, the
self-registered ``viewer`` who now needs to run the account registry); every
session for that user is revoked so the change takes effect on the next request.
A role decides who may change configuration and start engines — it is not a
money authority and can never enable live trading (Constitution Article 1).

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
    parser.add_argument(
        "--role",
        default=None,
        help=(
            "viewer | operator | admin (default operator when creating; on an "
            "existing user it changes the role)"
        ),
    )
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
        existing = [
            user for user in service.list_users() if user["email"] == args.email.lower()
        ]
        if args.disable or args.enable:
            if not existing:
                print(f"No user {args.email}", file=sys.stderr)
                return 1
            service.set_active(existing[0]["id"], args.enable)
            print(f"{args.email}: {'enabled' if args.enable else 'disabled'}")
            return 0

        if args.role is not None and args.role not in ROLES:
            print(f"role must be one of {ROLES}", file=sys.stderr)
            return 2

        if args.reset:
            if not existing:
                print(f"No user {args.email}", file=sys.stderr)
                return 1
            password = _read_password() if args.ask else sys.stdin.readline().strip()
            service.set_password(existing[0]["id"], password)
            print(f"{args.email}: password replaced and all sessions revoked")
            return 0

        if existing:
            # An existing user is never recreated. A self-registered person joins
            # as a viewer; promoting them is the one in-place change this command
            # makes (the password path is --reset), and it revokes their sessions
            # so the new role is the only role a token can carry.
            if args.role is None:
                print(
                    f"{args.email} already exists (role {existing[0]['role']}); "
                    "use --role to change it, --reset to set a password, or "
                    "--disable/--enable",
                    file=sys.stderr,
                )
                return 1
            updated = service.set_role(existing[0]["id"], args.role)
            print(f"{args.email}: role {updated['role']} (all sessions revoked)")
            return 0

        password = _read_password() if args.ask else sys.stdin.readline().strip()
        created = service.create_user(
            args.email, password, role=args.role or "operator", display_name=args.name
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
