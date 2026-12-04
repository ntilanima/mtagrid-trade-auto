"""Run the gateway as a Windows service (or in the foreground).

``pywin32`` is only needed for the service mode; the module imports cleanly on
Linux so the test suite and the docs build still work there.

    python -m mt5_bridge.service --foreground     # console, for a first run
    python -m mt5_bridge.service install
    python -m mt5_bridge.service start
    python -m mt5_bridge.service stop
    python -m mt5_bridge.service remove

The service runs *one* HTTP process.  Each MT5 account is a child process the
manager starts, so a terminal crash cannot take the gateway down with it.
"""

from __future__ import annotations

import logging
import sys
import threading
from typing import Any

__all__ = ["SERVICE_NAME", "main", "run_server"]

logger = logging.getLogger("mt5_bridge.service")

SERVICE_NAME = "MtaaGridMT5Gateway"
SERVICE_DISPLAY = "MtaaGrid MT5 Gateway"
SERVICE_DESCRIPTION = (
    "Multi-account MetaTrader 5 execution gateway for MtaaGrid Auto. "
    "Refuses live accounts by design."
)


def run_server(stop_event: threading.Event | None = None) -> None:
    """Serve the gateway until ``stop_event`` is set (or forever)."""

    import uvicorn

    from .app import create_app
    from .settings import BridgeSettings

    config = BridgeSettings()
    config.require_usable()
    kwargs: dict[str, Any] = {
        "host": config.mt5_bridge_host,
        "port": int(config.mt5_bridge_port),
        "log_level": "info",
        "access_log": False,
    }
    if config.tls_enabled:
        kwargs.update(
            ssl_certfile=config.mt5_bridge_tls_certfile,
            ssl_keyfile=config.mt5_bridge_tls_keyfile,
        )
    app = create_app(config)
    server = uvicorn.Server(uvicorn.Config(app, **kwargs))
    if stop_event is None:
        server.run()
        return

    thread = threading.Thread(target=server.run, name="mt5-gateway", daemon=True)
    thread.start()
    stop_event.wait()
    server.should_exit = True
    thread.join(timeout=10)


def _service_class():
    """The pywin32 service class, or ``None`` when pywin32 is absent."""

    try:
        import servicemanager  # noqa: F401
        import win32event
        import win32service
        import win32serviceutil
    except ImportError:
        return None

    class GatewayService(win32serviceutil.ServiceFramework):
        _svc_name_ = SERVICE_NAME
        _svc_display_name_ = SERVICE_DISPLAY
        _svc_description_ = SERVICE_DESCRIPTION

        def __init__(self, args):  # noqa: ANN001 - pywin32 signature
            super().__init__(args)
            self._stop = threading.Event()
            self._halt = win32event.CreateEvent(None, 0, 0, None)

        def SvcStop(self) -> None:  # noqa: N802 - pywin32 name
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            self._stop.set()
            win32event.SetEvent(self._halt)

        def SvcDoRun(self) -> None:  # noqa: N802 - pywin32 name
            servicemanager.LogInfoMsg(f"{SERVICE_DISPLAY} starting")
            try:
                run_server(self._stop)
            except Exception:  # noqa: BLE001 - report, never crash the SCM
                logger.exception("the gateway stopped unexpectedly")
                servicemanager.LogErrorMsg(f"{SERVICE_DISPLAY} failed; see its log")
            finally:
                servicemanager.LogInfoMsg(f"{SERVICE_DISPLAY} stopped")

    return GatewayService


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("--foreground", "-f"):
        run_server()
        return 0

    service = _service_class()
    if service is None:
        print(
            "pywin32 is not installed, so the Windows service mode is unavailable.\n"
            "Run the gateway in the foreground with:\n"
            "    python -m mt5_bridge.service --foreground\n"
            "or install pywin32 (pip install pywin32) and use install/start/stop.",
            file=sys.stderr,
        )
        return 2

    import win32serviceutil

    win32serviceutil.HandleCommandLine(service)
    return 0


if __name__ == "__main__":  # pragma: no cover - Windows entry point
    raise SystemExit(main())
