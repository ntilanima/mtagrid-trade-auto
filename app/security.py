"""HTTP security layer for MtaaGrid Auto.

The dashboard is *not* a security boundary.  Every restriction that protects
money is enforced here, server-side, before a route function runs:

=========================  ==========================================
Control                    Behaviour
=========================  ==========================================
Authentication             ``X-API-Key`` / ``Authorization: Bearer``
                           with a constant-time comparison.  Mandatory
                           outside development (see
                           ``Settings._environment_guard``).
Rate limiting              Fixed window per client and route class,
                           ``429`` with ``Retry-After``.
Body limit                 ``413`` above ``MAX_REQUEST_BYTES``.
Security headers           ``nosniff``, ``DENY`` framing, CSP, HSTS
                           behind TLS, ``no-store`` on ``/api``.
Correlation id             ``X-Request-ID`` accepted or generated,
                           echoed and logged with every event.
=========================  ==========================================

Nothing here can be switched off by a request: the switches come from the
process environment, and an authentication failure returns ``401`` without
revealing whether the path, the key format or the account exists.
"""

from __future__ import annotations

import hmac
import logging
import time
import uuid
from collections import deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.config import Settings, settings
from app.observability.logging import get_request_id, set_request_id

__all__ = [
    "AuthenticationMiddleware",
    "BodySizeLimitMiddleware",
    "RateLimitMiddleware",
    "RequestContextMiddleware",
    "SecurityHeadersMiddleware",
    "constant_time_match",
    "current_request_id",
    "install_security_middleware",
]

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"
API_KEY_HEADER = "X-API-Key"
#: A CORS preflight is exempt from authentication because the browser never
#: sends credentials with it; the real request that follows is authenticated.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def constant_time_match(candidate: str, expected: tuple[str, ...]) -> bool:
    """Compare ``candidate`` with every accepted key in constant time.

    ``hmac.compare_digest`` avoids a timing side channel, and the loop does not
    short-circuit, so the comparison cost does not depend on which key matched.
    """

    if not candidate or not expected:
        return False
    matched = False
    for key in expected:
        if hmac.compare_digest(candidate, key):
            matched = True
    return matched


def _client_host(request: Request, config: Settings) -> str:
    if config.trust_forwarded_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _is_public(path: str, config: Settings, method: str) -> bool:
    if method == "OPTIONS":
        return True
    if path in config.public_paths:
        return True
    if config.docs_available and (
        path.startswith("/docs") or path in ("/openapi.json", "/redoc")
    ):
        return True
    # Static assets (the dashboard, the operator console bundle and the
    # self-hosted chart library) carry no account data and must load before a
    # key can be entered.  Everything under /api still requires one.
    if path.startswith("/static/") or path == "/app" or path.startswith("/app/"):
        return True
    return False


def _unauthorized(message: str, code: str) -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"detail": message, "code": code},
        headers={"WWW-Authenticate": 'X-API-Key realm="mtaagrid"'},
    )


def current_request_id() -> str:
    """Correlation id of the request being served (``-`` outside one)."""

    return get_request_id()


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach a correlation id to every request and log the outcome."""

    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        inbound = request.headers.get(REQUEST_ID_HEADER, "")
        # Only accept a sane, short, printable id; never trust a header blindly.
        if inbound and len(inbound) <= 64 and inbound.isprintable():
            request_id = inbound
        else:
            request_id = uuid.uuid4().hex
        set_request_id(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            duration = round((time.perf_counter() - started) * 1000, 2)
            logger.exception(
                "Unhandled error",
                extra={
                    "event": "request_failed",
                    "path": request.url.path,
                    "method": request.method,
                    "duration_ms": duration,
                },
            )
            set_request_id("-")
            raise
        duration = round((time.perf_counter() - started) * 1000, 2)
        response.headers[REQUEST_ID_HEADER] = request_id
        level = logging.WARNING if response.status_code >= 400 else logging.INFO
        logger.log(
            level,
            "HTTP %s %s -> %s",
            request.method,
            request.url.path,
            response.status_code,
            extra={
                "event": "http_request",
                "path": request.url.path,
                "method": request.method,
                "status_code": response.status_code,
                "duration_ms": duration,
            },
        )
        set_request_id("-")
        return response


class AuthenticationMiddleware(BaseHTTPMiddleware):
    """Require the API key (or a user token) when authentication is configured.

    Two credentials, deliberately different in reach:

    * the **API key** is machine authority — it is what a server, a script or an
      operator console on the same host uses, and it can do everything the API
      exposes;
    * a **user token** is an identity with a role, and a role below ``operator``
      cannot change anything (no POST/PUT/PATCH/DELETE outside the auth surface).

    Neither can enable live trading: that is not a permission this layer holds.
    """

    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        config = settings
        if not config.auth_required:
            return await call_next(request)
        if _is_public(request.url.path, config, request.method):
            return await call_next(request)
        # A client must be able to log in before it holds a token.
        if request.url.path in config.auth_public_path_set:
            return await call_next(request)

        supplied = request.headers.get(API_KEY_HEADER, "")
        bearer = ""
        if not supplied:
            authorization = request.headers.get("authorization", "")
            scheme, _, credentials = authorization.partition(" ")
            if scheme.lower() == "bearer":
                bearer = credentials.strip()
                supplied = bearer

        if supplied and constant_time_match(supplied, config.api_keys):
            # Machine authority, unchanged from before user accounts existed.
            request.state.user = {"id": "api-key", "role": "admin", "kind": "api-key"}
            return await call_next(request)

        if bearer and config.user_login_available:
            resolved = self._resolve_token(bearer)
            if resolved is not None:
                request.state.user = resolved
                if not _role_permits(request.method, resolved.get("role", "")):
                    logger.warning(
                        "Role refused a write",
                        extra={
                            "event": "auth_role_refused",
                            "user": resolved.get("id"),
                            "role": resolved.get("role"),
                            "path": request.url.path,
                            "method": request.method,
                        },
                    )
                    return JSONResponse(
                        status_code=403,
                        content={
                            "detail": "this role may read but not change anything",
                            "code": "ROLE_REQUIRED",
                        },
                    )
                return await call_next(request)

        logger.warning(
            "Authentication failed",
            extra={
                "event": "auth_failed",
                "path": request.url.path,
                "method": request.method,
                "reason": "missing_key" if not supplied else "invalid_key",
            },
        )
        return _unauthorized(
            "A valid API key or user token is required.",
            "AUTH_REQUIRED" if not supplied else "AUTH_INVALID",
        )

    @staticmethod
    def _resolve_token(token: str) -> dict | None:
        """Verify a user token.  A failure here is a refusal, never a fallback."""

        try:
            from app.auth.service import AuthService

            return AuthService(settings).verify_access_token(token)
        except Exception as exc:  # noqa: BLE001 - any failure is a refusal
            code = str(getattr(exc, "code", "AUTH_INVALID"))
            logger.warning(
                "User token refused",
                extra={"event": "auth_token_refused", "code": code},
            )
            return None


def _role_permits(method: str, role: str) -> bool:
    """``viewer`` reads; ``operator``/``admin`` write.  Nothing else is implied."""

    if method in SAFE_METHODS:
        return True
    if role == "admin":
        return True
    if role == "operator":
        return True
    return False


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Fixed-window rate limit per client, with a smaller budget for writes.

    By default the limiter is process-local.  When ``rate_limit_redis_url`` is set
    (or ``rate_limit_backend=redis``), the counter is stored in Redis so that
    multiple worker processes enforce a single shared limit (SEC-2).
    """

    def __init__(self, app) -> None:  # noqa: ANN001
        super().__init__(app)
        self._buckets: dict[tuple[str, str], deque[float]] = {}
        self._redis = None
        self._redis_available = False

    def _get_redis(self):
        """Lazily connect to Redis.  Returns None if unavailable."""
        if self._redis is not None:
            return self._redis if self._redis_available else None

        backend = getattr(settings, "rate_limit_backend", "auto")
        redis_url = getattr(settings, "rate_limit_redis_url", "")

        if backend == "local":
            self._redis_available = False
            return None
        if backend == "redis" and not redis_url:
            #: A configuration error must not pass for a working shared limiter.
            logger.warning(
                "RATE_LIMIT_BACKEND=redis but RATE_LIMIT_REDIS_URL is empty; "
                "the limiter is process-local",
                extra={"event": "rate_limit_redis_misconfigured"},
            )
            self._redis_available = False
            return None
        if backend == "auto" and not redis_url:
            self._redis_available = False
            return None

        try:
            import redis as redis_lib

            client = redis_lib.from_url(redis_url, decode_responses=True)
            client.ping()
            self._redis = client
            self._redis_available = True
            return self._redis
        except Exception as exc:  # noqa: BLE001 - Redis outage must not stop the app
            #: Falls back rather than stopping the app, but the fallback is weaker
            #: (workers × budget). It is reported here and in the event log so the
            #: degradation is visible instead of silent.
            logger.warning(
                "Rate limit Redis unavailable; using process-local counters "
                "(the effective limit scales with the worker count): %s",
                type(exc).__name__,
                extra={"event": "rate_limit_redis_unavailable"},
            )
            self._redis_available = False
            self._redis = None
            return None

    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        config = settings
        if not config.rate_limit_enabled or config.rate_limit_requests <= 0:
            return await call_next(request)
        path = request.url.path
        if path in config.public_paths:
            return await call_next(request)

        write = request.method not in SAFE_METHODS
        budget = config.rate_limit_requests
        if write:
            # A write costs more: control actions are not bulk operations.
            budget = max(1, budget // 4)
        window = max(1, config.rate_limit_window_seconds)
        host = _client_host(request, config)
        key = f"ratelimit:{host}:{'write' if write else 'read'}"

        # Try Redis first (cross-worker enforcement, SEC-2)
        redis_client = self._get_redis()
        if redis_client is not None:
            try:
                current = redis_client.incr(key)
                if current == 1:
                    redis_client.expire(key, window)
                if current > budget:
                    ttl = redis_client.ttl(key)
                    retry_after = max(1, ttl if ttl > 0 else window)
                    return JSONResponse(
                        status_code=429,
                        content={
                            "detail": "Too many requests. Slow down and retry.",
                            "code": "RATE_LIMITED",
                        },
                        headers={"Retry-After": str(retry_after)},
                    )
                return await call_next(request)
            except Exception as exc:  # noqa: BLE001 - Redis failure falls back to local
                logger.warning(
                    "Rate limit Redis call failed; process-local counters in use: %s",
                    type(exc).__name__,
                    extra={"event": "rate_limit_redis_failed"},
                )
                self._redis_available = False
                self._redis = None

        # Process-local fallback
        bucket_key = (host, "write" if write else "read")
        bucket = self._buckets.setdefault(bucket_key, deque())
        now = time.monotonic()
        cutoff = now - window
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= budget:
            retry_after = max(1, int(window - (now - bucket[0])))
            logger.warning(
                "Rate limit exceeded",
                extra={
                    "event": "rate_limited",
                    "path": path,
                    "method": request.method,
                    "count": len(bucket),
                },
            )
            return JSONResponse(
                status_code=429,
                content={
                    "detail": "Too many requests. Slow down and retry.",
                    "code": "RATE_LIMITED",
                },
                headers={"Retry-After": str(retry_after)},
            )
        bucket.append(now)
        return await call_next(request)


class BodySizeLimitMiddleware:
    """Reject oversized bodies before a route parses them.

    ``Content-Length`` is checked up front; the body is also counted while it
    streams, because a chunked request declares no length.
    """

    def __init__(self, app) -> None:  # noqa: ANN001
        self.app = app

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = settings.max_request_bytes
        if limit <= 0:
            return await self.app(scope, receive, send)

        headers = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                if int(declared) > limit:
                    return await self._too_large(scope, receive, send)
            except ValueError:  # pragma: no cover - malformed header
                return await self._too_large(scope, receive, send)

        received = 0
        response_started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge()
            return message

        async def tracked_send(message):  # noqa: ANN001
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            return await self.app(scope, limited_receive, tracked_send)
        except _BodyTooLarge:
            if response_started:  # pragma: no cover - cannot rewrite headers
                raise
            return await self._too_large(scope, receive, send)

    async def _too_large(self, scope, receive, send):  # noqa: ANN001
        response = JSONResponse(
            status_code=413,
            content={
                "detail": "Request body is larger than the configured limit.",
                "code": "REQUEST_TOO_LARGE",
            },
        )
        await response(scope, receive, send)


class _BodyTooLarge(Exception):
    """Internal signal raised by the limited receive channel."""


_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

#: The React console is a bundled module graph with no inline script, so it gets
#: no ``'unsafe-inline'`` for scripts.  Only the legacy single-file dashboard
#: needs that relaxation (it ships its JavaScript inline).
_CSP_STRICT = _CSP.replace("script-src 'self' 'unsafe-inline'", "script-src 'self'")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add the browser-hardening headers to every response."""

    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        response: Response = await call_next(request)
        if not settings.security_headers_enabled:
            return response
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "no-referrer")
        headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        csp = _CSP_STRICT if request.url.path.startswith("/app") else _CSP
        headers.setdefault("Content-Security-Policy", csp)
        if request.url.path.startswith("/api"):
            headers.setdefault("Cache-Control", "no-store")
        forwarded = request.headers.get("x-forwarded-proto", "")
        if request.url.scheme == "https" or forwarded == "https":
            headers.setdefault(
                "Strict-Transport-Security", "max-age=63072000; includeSubDomains"
            )
        return response


def install_security_middleware(application, config: Settings | None = None) -> None:
    """Install the stack in the one correct order (outermost first).

    Starlette runs the *last added* middleware first, so this helper exists to
    stop the ordering being re-derived (and got wrong) at each call site.
    """

    cfg = config or settings
    if cfg.cors_origins:
        from starlette.middleware.cors import CORSMiddleware

        application.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Content-Type", API_KEY_HEADER, REQUEST_ID_HEADER],
            max_age=600,
        )
    if cfg.allowed_host_list:
        from starlette.middleware.trustedhost import TrustedHostMiddleware

        application.add_middleware(
            TrustedHostMiddleware, allowed_hosts=cfg.allowed_host_list
        )
    application.add_middleware(SecurityHeadersMiddleware)
    application.add_middleware(BodySizeLimitMiddleware)
    application.add_middleware(RateLimitMiddleware)
    application.add_middleware(AuthenticationMiddleware)
    application.add_middleware(RequestContextMiddleware)
