"""Process entry point: ``python -m bridge.mt5_bridge`` (or ``python server.py``).

Start-up is deliberately strict. A bridge that cannot authenticate its own
callers, or has no terminal credentials, exits with a non-zero code instead of
running in a state where an order could be accepted from the wrong caller.
"""

from __future__ import annotations

import logging
import sys

from .settings import BridgeConfigError, BridgeSettings

logger = logging.getLogger("mt5_bridge")


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    settings = BridgeSettings()
    try:
        settings.require_usable()
    except BridgeConfigError as exc:
        # Never echo the values: a misconfiguration message must not leak them.
        print(f"MT5 bridge configuration error: {exc}", file=sys.stderr)
        return 2
    if not settings.legacy_account_configured:
        logger.info(
            "No default terminal account is configured; the gateway will serve "
            "accounts added through POST /accounts/{account_id}."
        )

    try:
        import uvicorn
    except ImportError:  # pragma: no cover - deployment problem
        print(
            "uvicorn is not installed. Run: pip install -r bridge/requirements.txt",
            file=sys.stderr,
        )
        return 2

    from .app import create_app

    app = create_app(settings)
    options: dict[str, object] = {
        "host": settings.mt5_bridge_host,
        "port": int(settings.mt5_bridge_port),
        "log_level": "info",
        "access_log": False,  # a request path is enough to leak an order id
    }
    if settings.tls_enabled:
        options["ssl_certfile"] = settings.mt5_bridge_tls_certfile
        options["ssl_keyfile"] = settings.mt5_bridge_tls_keyfile
        logger.info(
            "MT5 bridge starting with TLS",
            extra={"event": "mt5_bridge_start_tls", "port": settings.mt5_bridge_port},
        )
    else:
        logger.warning(
            "MT5 bridge starting WITHOUT TLS: bind it to 127.0.0.1 or a private "
            "network, never to a public interface",
            extra={"event": "mt5_bridge_start_plain", "port": settings.mt5_bridge_port},
        )
    uvicorn.run(app, **options)
    return 0


if __name__ == "__main__":  # pragma: no cover - module execution
    raise SystemExit(main())
