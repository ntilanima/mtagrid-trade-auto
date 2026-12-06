"""Render and check a **cloud-hosted** bridge's configuration.

The bridge never learns where it runs; what changes in the cloud is *who can
reach it* and *who holds the shared secret*. Those are the two things a
provisioning script must not get wrong, so they are decided here — in Python,
unit-tested on Linux — instead of in a PowerShell one-liner:

* the bearer token is generated with :func:`generate_token` (48 characters, far
  above the bridge's 16-character minimum) and never appears in a "safe" report;
* the live switch is **two-key**: ``MT5_BRIDGE_ALLOW_LIVE=true`` is written only
  when the caller passes both ``allow_live`` and ``confirm_live``. A cloud VM is
  exactly where that switch gets turned on by accident;
* an existing ``.env.bridge`` keeps its token unless rotation is explicitly
  requested, so re-running the installer cannot lock the Ubuntu side out.

This module imports nothing from ``app.*`` and performs no I/O unless
:func:`write_env` is called.

Usage (on the bridge host, from the repository root)::

    python -m bridge.mt5_bridge.provision --check
    python -m bridge.mt5_bridge.provision --apply --print-token
    python -m bridge.mt5_bridge.provision --check --allow-live        # refused
    python -m bridge.mt5_bridge.provision --check --allow-live --confirm-live
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .settings import DEFAULT_SYMBOLS

__all__ = [
    "CLOUD_ENV_FILE",
    "LOOPBACK_HOSTS",
    "MIN_TOKEN_LENGTH",
    "ProvisionError",
    "ProvisionRequest",
    "client_env_lines",
    "generate_token",
    "plan",
    "public_url",
    "render_env",
    "write_env",
]

#: Where the installer writes the bridge's own configuration (repo-relative).
CLOUD_ENV_FILE = Path("bridge") / ".env.bridge"

#: Binding the bridge to one of these is not exposed to any network.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

#: The bridge refuses a shorter token at start-up (`MT5_BRIDGE_MIN_TOKEN_LENGTH`).
MIN_TOKEN_LENGTH = 16


class ProvisionError(RuntimeError):
    """A configuration that must not be written, with a stable code."""

    code = "PROVISION_REFUSED"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code


@dataclass(frozen=True)
class ProvisionRequest:
    """Everything the bridge host needs, validated before anything is written."""

    symbols: tuple[str, ...] = DEFAULT_SYMBOLS
    allowed_servers: tuple[str, ...] = ()
    token: str = ""
    host: str = "127.0.0.1"
    port: int = 8765
    max_sessions: int = 4
    idle_ttl_seconds: int = 900
    terminal_path: str = ""
    terminal_root: str = ""
    symbol_suffix: str = ""
    allow_live: bool = False
    confirm_live: bool = False
    #: True when a TLS reverse proxy (Caddy, nginx, Cloudflare Tunnel) terminates
    #: TLS in front of the bridge, so the bridge itself binds plain HTTP.
    behind_tls_proxy: bool = False
    notes: tuple[str, ...] = ()


def generate_token() -> str:
    """A fresh shared secret: 48 URL-safe characters."""

    return secrets.token_urlsafe(36)


def _clean_symbols(values: Iterable[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    for value in values:
        name = str(value or "").strip().upper()
        if not name:
            continue
        shape = name.replace(".", "").replace("#", "").replace("_", "").replace("-", "")
        if not shape.isalnum():
            raise ProvisionError(
                f"symbol {name!r} is not a plain instrument name",
                code="SYMBOL_INVALID",
            )
        if name not in cleaned:
            cleaned.append(name)
    if not cleaned:
        raise ProvisionError(
            "at least one symbol is required (MT5_BRIDGE_SYMBOLS)",
            code="SYMBOLS_EMPTY",
        )
    return tuple(cleaned)


def _validate(request: ProvisionRequest) -> ProvisionRequest:
    """Return the effective request, or refuse one nobody should run."""

    symbols = _clean_symbols(request.symbols)
    token = (request.token or "").strip()
    if token and len(token) < MIN_TOKEN_LENGTH:
        raise ProvisionError(
            f"MT5_BRIDGE_TOKEN must be at least {MIN_TOKEN_LENGTH} characters; "
            "leave it empty to have one generated",
            code="TOKEN_TOO_SHORT",
        )
    if request.allow_live and not request.confirm_live:
        # Two keys, one decision: writing the live switch is a deliberate act,
        # never a flag that rides along with an installer.
        raise ProvisionError(
            "refusing to write MT5_BRIDGE_ALLOW_LIVE=true without "
            "--confirm-live: a cloud host is exactly where this gets turned on "
            "by accident",
            code="LIVE_CONFIRMATION_REQUIRED",
        )
    if not 1 <= int(request.port) <= 65_535:
        raise ProvisionError(f"port {request.port!r} is not valid", code="PORT_INVALID")
    if not 1 <= int(request.max_sessions) <= 32:
        raise ProvisionError(
            "MT5_BRIDGE_MAX_SESSIONS must be 1-32", code="MAX_SESSIONS_INVALID"
        )
    if not 60 <= int(request.idle_ttl_seconds) <= 86_400:
        raise ProvisionError(
            "MT5_BRIDGE_IDLE_TTL_SECONDS must be 60-86400", code="IDLE_TTL_INVALID"
        )

    root = (request.terminal_root or "").strip()
    path = (request.terminal_path or "").strip()
    if root and path:
        root_path = Path(root)
        if not root_path.is_absolute():
            raise ProvisionError(
                "MT5_BRIDGE_TERMINAL_ROOT must be an absolute path",
                code="TERMINAL_ROOT_INVALID",
            )
        try:
            Path(path).resolve().relative_to(root_path.resolve())
        except (ValueError, OSError) as exc:
            raise ProvisionError(
                "MT5_TERMINAL_PATH must live under MT5_BRIDGE_TERMINAL_ROOT",
                code="TERMINAL_PATH_OUTSIDE_ROOT",
            ) from exc

    suffix = (request.symbol_suffix or "").strip()
    if suffix and not suffix.startswith((".", "#", "_", "-")):
        raise ProvisionError(
            "MT5_SYMBOL_SUFFIX must include the broker's separator, e.g. '.r'",
            code="SYMBOL_SUFFIX_INVALID",
        )

    host = (request.host or "127.0.0.1").strip()
    exposed = host.lower() not in LOOPBACK_HOSTS
    notes: list[str] = []
    if exposed and not request.behind_tls_proxy:
        notes.append(
            "the bridge binds a non-loopback address with no TLS proxy declared: "
            "put it behind a TLS proxy or a tunnel, or bind 127.0.0.1"
        )
    if host in {"0.0.0.0", "::", "[::]"}:
        notes.append(
            "the bind is a wildcard, so the client URL cannot be derived: replace "
            "<bridge-host> with the address the Ubuntu host reaches"
        )
    if exposed and not request.allowed_servers:
        notes.append(
            "MT5_BRIDGE_ALLOWED_SERVERS is empty: any broker server the caller "
            "names will be accepted. Pin the servers this host serves"
        )
    if request.allow_live and request.behind_tls_proxy:
        notes.append(
            "MT5_BRIDGE_ALLOW_LIVE is armed: the Ubuntu side still needs each "
            "account's recorded authorisation, execution_mode=live and a released "
            "kill switch before a live order can exist"
        )

    return ProvisionRequest(
        symbols=symbols,
        allowed_servers=tuple(
            str(name).strip() for name in request.allowed_servers if str(name).strip()
        ),
        token=token or generate_token(),
        host=host,
        port=int(request.port),
        max_sessions=int(request.max_sessions),
        idle_ttl_seconds=int(request.idle_ttl_seconds),
        terminal_path=path,
        terminal_root=root,
        symbol_suffix=suffix,
        allow_live=bool(request.allow_live),
        confirm_live=bool(request.confirm_live),
        behind_tls_proxy=bool(request.behind_tls_proxy),
        notes=tuple(notes),
    )


def render_env(request: ProvisionRequest) -> str:
    """The ``.env.bridge`` file for a cloud host, comments included.

    The account credentials are deliberately empty: a cloud gateway is
    multi-account, and each account's login/password/server arrives in the
    session-start body from the Ubuntu side's encrypted store. A password stored
    on the bridge host would be a second copy of a secret that already has a home.
    """

    settings = _validate(request)
    lines = [
        "# Generated by: python -m bridge.mt5_bridge.provision --apply",
        "# This file is a secret. Restrict it to the service account, e.g.:",
        '#   icacls bridge\\.env.bridge /inheritance:r /grant:r "*S-1-5-18:F" "SYSTEM:(R)"',
        "",
        "# --- Shared secret the Ubuntu application sends as a bearer token.",
        "MT5_BRIDGE_TOKEN=" + settings.token,
        "",
        "# --- No default account: sessions are started per account by the",
        "#     Ubuntu application, which holds the encrypted credentials.",
        "MT5_LOGIN=",
        "MT5_PASSWORD=",
        "MT5_SERVER=",
        "MT5_TERMINAL_PATH=" + settings.terminal_path,
        "MT5_SYMBOL_SUFFIX=" + settings.symbol_suffix,
        "",
        "# --- Service binding. A TLS proxy in front terminates the public TLS.",
        "MT5_BRIDGE_HOST=" + settings.host,
        f"MT5_BRIDGE_PORT={settings.port}",
        "",
        "# --- Symbols this gateway will accept. Anything else is refused.",
        "MT5_BRIDGE_SYMBOLS=" + ",".join(settings.symbols),
        "",
        "# --- Multi-account guard rails.",
        f"MT5_BRIDGE_MAX_SESSIONS={settings.max_sessions}",
        f"MT5_BRIDGE_IDLE_TTL_SECONDS={settings.idle_ttl_seconds}",
        "MT5_BRIDGE_ALLOWED_SERVERS=" + ",".join(settings.allowed_servers),
        "MT5_BRIDGE_TERMINAL_ROOT=" + settings.terminal_root,
        "",
        "# --- Safety ceilings (the terminal's own limits still apply).",
        "MT5_BRIDGE_MAX_VOLUME=5",
        "MT5_BRIDGE_TIMEOUT_SECONDS=20",
        "MT5_MAGIC=770001",
        "MT5_DEVIATION_POINTS=20",
        "",
        "# --- AM-2: may this host carry a real-money session?",
        "#     One of two keys; the other is the per-account authorisation",
        "#     recorded on the Ubuntu side.",
        "MT5_BRIDGE_ALLOW_LIVE=" + ("true" if settings.allow_live else "false"),
        "",
        "# --- TLS terminated by the bridge itself (unused behind a proxy).",
        "MT5_BRIDGE_TLS_CERTFILE=",
        "MT5_BRIDGE_TLS_KEYFILE=",
        "",
    ]
    return "\n".join(lines)


def client_env_lines(url: str, token: str) -> list[str]:
    """The Ubuntu-side ``.env`` lines, ready to paste once."""

    return [
        "MT5_ENABLED=true",
        "MT5_SIMULATED=false",
        f"MT5_BRIDGE_URL={url.rstrip('/')}",
        "MT5_BRIDGE_TOKEN=" + token,
    ]


def public_url(request: ProvisionRequest) -> str:
    """The URL the Ubuntu host should use, from the request's own posture.

    A wildcard bind is not a dialable address, so the caller gets a placeholder
    rather than ``0.0.0.0`` pasted into an env file.
    """

    settings = _validate(request)
    if settings.behind_tls_proxy:
        return f"https://{settings.host}"
    if settings.host.strip() in {"0.0.0.0", "::", "[::]", ""}:
        return f"http://<bridge-host>:{settings.port}"
    return f"http://{settings.host}:{settings.port}"


def plan(
    request: ProvisionRequest, *, env_file: Path | str = CLOUD_ENV_FILE
) -> dict[str, Any]:
    """A **secret-free** summary of what would be written, and why.

    The token is reported only by its length and a fingerprint, so this dict can
    be printed in a log, a ticket or a screenshot.
    """

    settings = _validate(request)
    fingerprint = hashlib.sha256(settings.token.encode("utf-8")).hexdigest()[:12]
    return {
        "env_file": str(env_file),
        "host": settings.host,
        "port": settings.port,
        "public_url": public_url(settings),
        "symbols": list(settings.symbols),
        "allowed_servers": list(settings.allowed_servers),
        "max_sessions": settings.max_sessions,
        "idle_ttl_seconds": settings.idle_ttl_seconds,
        "symbol_suffix": settings.symbol_suffix,
        "terminal_path": settings.terminal_path,
        "terminal_root": settings.terminal_root,
        "allow_live": settings.allow_live,
        "behind_tls_proxy": settings.behind_tls_proxy,
        "token_length": len(settings.token),
        "token_fingerprint": fingerprint,
        "live_armed_in_two_keys": bool(settings.allow_live and settings.confirm_live),
        "notes": list(settings.notes),
        "next": [
            "start the terminal once and log into the account it should serve",
            "python -m bridge.mt5_bridge   (or install it as a service)",
            "on the Ubuntu host: scripts/verify_mt5_gateway.py --require-terminal",
        ],
    }


def write_env(
    request: ProvisionRequest,
    *,
    env_file: Path | str = CLOUD_ENV_FILE,
    rotate_token: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Write the env file, idempotently, and report what happened.

    An existing token is **reused** unless ``rotate_token`` is set: re-running an
    installer must not silently break the Ubuntu side's bearer token. On POSIX
    the file is written ``0600``; on Windows the ACL is the control (see the
    generated comment).
    """

    target = Path(env_file)
    # Resolve **once**: an empty token is generated here, and every later call
    # sees the concrete value. Before this, ``plan`` generated one token for the
    # report and ``render_env`` generated another for the file — the report's
    # fingerprint described a secret that was never written.
    settings = _validate(request)
    reused = False
    if target.exists() and not rotate_token:
        existing = _read_token(target)
        if existing:
            settings = ProvisionRequest(
                symbols=settings.symbols,
                allowed_servers=settings.allowed_servers,
                token=existing,
                host=settings.host,
                port=settings.port,
                max_sessions=settings.max_sessions,
                idle_ttl_seconds=settings.idle_ttl_seconds,
                terminal_path=settings.terminal_path,
                terminal_root=settings.terminal_root,
                symbol_suffix=settings.symbol_suffix,
                allow_live=settings.allow_live,
                confirm_live=settings.confirm_live,
                behind_tls_proxy=settings.behind_tls_proxy,
            )
            reused = True

    result = {
        **plan(settings, env_file=target),
        "written": False,
        "token_reused": reused,
        "token_rotated": bool(rotate_token and target.exists()),
    }
    if dry_run:
        return result

    target.parent.mkdir(parents=True, exist_ok=True)
    # Write-then-replace, so a crash cannot leave a half-written secret file.
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(render_env(settings), encoding="utf-8")
    try:
        os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:  # pragma: no cover - Windows without POSIX modes
        pass
    temporary.replace(target)
    result["written"] = True
    return result


def _read_token(path: Path) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "MT5_BRIDGE_TOKEN":
                return value.strip()
    except OSError:
        return ""
    return ""


def _printable(
    result: dict[str, Any], *, token: str = "", url: str = ""
) -> None:
    print(f"env file      : {result['env_file']}")
    proxy = " (behind a TLS proxy)" if result["behind_tls_proxy"] else ""
    print(f"bind          : {result['host']}:{result['port']}{proxy}")
    print(f"public URL    : {result['public_url']}")
    print(f"symbols       : {', '.join(result['symbols'])}")
    print(f"servers       : {', '.join(result['allowed_servers']) or '(any)'}")
    print(f"max sessions  : {result['max_sessions']}")
    print(
        "allow live    : "
        f"{result['allow_live']} (two keys: {result['live_armed_in_two_keys']})"
    )
    print(
        "token         : "
        f"length {result['token_length']}, fingerprint {result['token_fingerprint']}"
    )
    for note in result["notes"]:
        print(f"note          : {note}")
    print(
        "written       : "
        f"{result['written']} (reused: {result['token_reused']}, "
        f"rotated: {result['token_rotated']})"
    )
    if token:
        print("")
        print("Ubuntu-side .env (paste once, then treat it as a secret):")
        for line in client_env_lines(url or str(result["public_url"]), token):
            print("  " + line)
    else:
        print("")
        print("Token not printed. --apply writes it to the env file; add")
        print("--print-token to display it once on the same command.")


def _request_from_args(args: argparse.Namespace) -> ProvisionRequest:
    return ProvisionRequest(
        symbols=tuple(part for part in args.symbols.split(",") if part.strip()),
        allowed_servers=tuple(
            part for part in args.allowed_servers.split(",") if part.strip()
        ),
        token=args.token,
        host=args.host,
        port=args.port,
        max_sessions=args.max_sessions,
        idle_ttl_seconds=args.idle_ttl_seconds,
        terminal_path=args.terminal_path,
        terminal_root=args.terminal_root,
        symbol_suffix=args.symbol_suffix,
        allow_live=args.allow_live,
        confirm_live=args.confirm_live,
        behind_tls_proxy=args.behind_tls_proxy,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render and check a cloud-hosted MT5 bridge's .env.bridge."
    )
    parser.add_argument("--env-file", default=str(CLOUD_ENV_FILE))
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--allowed-servers", default="")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--max-sessions", type=int, default=4)
    parser.add_argument("--idle-ttl-seconds", type=int, default=900)
    parser.add_argument("--terminal-path", default="")
    parser.add_argument("--terminal-root", default="")
    parser.add_argument("--symbol-suffix", default="")
    parser.add_argument("--allow-live", action="store_true")
    parser.add_argument("--confirm-live", action="store_true")
    parser.add_argument("--behind-tls-proxy", action="store_true")
    parser.add_argument(
        "--token", default="", help="reuse a known token instead of generating one"
    )
    parser.add_argument(
        "--rotate-token",
        action="store_true",
        help="replace the token of an existing env file (breaks the old caller)",
    )
    parser.add_argument(
        "--apply", action="store_true", help="write the env file (default is --check)"
    )
    parser.add_argument(
        "--print-token",
        action="store_true",
        help="with --apply, print the Ubuntu-side lines including the token once",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    request = _request_from_args(args)
    try:
        if args.apply:
            result = write_env(
                request, env_file=args.env_file, rotate_token=args.rotate_token
            )
        else:
            result = {
                **plan(request, env_file=args.env_file),
                "written": False,
                "token_reused": False,
                "token_rotated": False,
            }
    except ProvisionError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 1

    if args.json:
        # The token is never in this payload: it lives in the file, not the report.
        print(json.dumps(result, indent=2))
        return 0

    token = ""
    if args.apply and args.print_token:
        token = _read_token(Path(args.env_file))
    _printable(result, token=token, url=str(result["public_url"]))
    return 0


if __name__ == "__main__":  # pragma: no cover - entry point
    raise SystemExit(main())
