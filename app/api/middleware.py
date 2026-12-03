"""HTTP safety middleware.

There is no order, execution or funding route in the application.  The
middleware additionally refuses any request that looks like it is trying to
reach one, so a future mistake cannot quietly expose a path.
"""

from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.config import settings
from app.safety import FORBIDDEN_REQUEST_PATTERN


class SafetyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        if FORBIDDEN_REQUEST_PATTERN.search(request.url.path):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "Order execution, live trading and funding are not available. "
                        "MtaaGrid Auto is research and paper-trading only."
                    ),
                    "code": "EXECUTION_UNAVAILABLE",
                    "live_trading_enabled": False,
                },
            )

        response = await call_next(request)
        response.headers["X-MtaaGrid-Mode"] = settings.trading_mode
        response.headers["X-Execution"] = "disabled"
        return response
