"""Process entry point: ``python -m mt5_provider``.

Start-up is strict on purpose. A bridge that cannot authenticate its own callers,
or that would let the simulator carry real money, exits non-zero instead of
serving a configuration nobody should run.
"""

from __future__ import annotations

import logging
import sys

from .app import create_app
from .settings import ProviderConfigError, ProviderSettings

logger = logging.getLogger("mt5_provider")


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    settings = ProviderSettings()
    try:
        settings.require_usable()
    except ProviderConfigError as exc:
        # Never echo a value: a misconfiguration message must not leak a secret.
        print(f"MT5 provider bridge configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        import uvicorn
    except ImportError:  # pragma: no cover - deployment problem
        print(
            "uvicorn is not installed. Run: pip install -r bridge/requirements.txt",
            file=sys.stderr,
        )
        return 2

    app = create_app(settings)
    options: dict[str, object] = {
        "host": settings.mt5_provider_host,
        "port": int(settings.mt5_provider_port),
        "log_level": "info",
        "access_log": False,  # a request path is enough to leak an order id
    }
    if settings.tls_enabled:
        options["ssl_certfile"] = settings.mt5_provider_tls_certfile
        options["ssl_keyfile"] = settings.mt5_provider_tls_keyfile
        logger.info(
            "MT5 provider bridge starting with TLS",
            extra={"event": "mt5_provider_start_tls", "port": settings.mt5_provider_port},
        )
    else:
        logger.warning(
            "MT5 provider bridge starting WITHOUT TLS: bind 127.0.0.1 or a private "
            "network, never a public interface",
            extra={"event": "mt5_provider_start_plain"},
        )
    uvicorn.run(app, **options)
    return 0


if __name__ == "__main__":  # pragma: no cover - module execution
    raise SystemExit(main())
