"""cTrader Open API OAuth 2.0 client.

Endpoints and semantics are taken from Spotware's documentation, not invented:

* authorisation page `https://id.ctrader.com/my/settings/openapi/grantingaccess/`
  with ``client_id``, ``redirect_uri``, ``scope`` and ``product=web``;
* token endpoint `https://openapi.ctrader.com/apps/token`, called with
  ``grant_type`` in the query string, for both ``authorization_code`` and
  ``refresh_token``;
* the token response carries ``accessToken``, ``refreshToken``, ``expiresIn``,
  ``tokenType`` (and ``errorCode``/``description`` on failure);
* an access token lives 2,628,000 seconds (~30 days) and the refresh token has
  no expiry but is single-use.

The client never logs a token, a client secret or a URL that contains one.  A
failure is reported with the provider's ``errorCode`` and description only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlencode

import httpx

__all__ = [
    "ACCESS_TOKEN_LIFETIME_SECONDS",
    "AUTHORISATION_URL",
    "DEMO_HOST",
    "JSON_WS_PORT",
    "LIVE_HOST",
    "OAuthError",
    "PROTOBUF_PORT",
    "TOKEN_URL",
    "CTraderOAuth",
    "TokenSet",
    "environment_for_host",
    "host_for_environment",
]

logger = logging.getLogger(__name__)

AUTHORISATION_URL = "https://id.ctrader.com/my/settings/openapi/grantingaccess/"
TOKEN_URL = "https://openapi.ctrader.com/apps/token"
DEMO_HOST = "demo.ctraderapi.com"
LIVE_HOST = "live.ctraderapi.com"
PROTOBUF_PORT = 5035
JSON_WS_PORT = 5036
#: Documented access-token lifetime (~30 days).
ACCESS_TOKEN_LIFETIME_SECONDS = 2_628_000
DEFAULT_SCOPE = "trading"
SCOPES = ("trading", "accounts")


def host_for_environment(environment: str) -> str:
    """The proxy host for a broker environment.  Never guessed."""

    value = (environment or "").strip().lower()
    if value == "demo":
        return DEMO_HOST
    if value == "live":
        return LIVE_HOST
    raise ValueError(f"unknown cTrader environment {environment!r}")


def environment_for_host(host: str) -> str:
    value = (host or "").strip().lower()
    if value.startswith("live") or ".live." in value:
        return "live"
    return "demo"


class OAuthError(RuntimeError):
    """An OAuth step failed.  Carries the provider code, never a secret."""

    def __init__(self, code: str, description: str = "") -> None:
        self.code = code
        self.description = description
        message = f"{code}" + (f": {description}" if description else "")
        super().__init__(message)


@dataclass(frozen=True)
class TokenSet:
    """One token response.  ``repr`` deliberately hides both tokens."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    token_type: str = "bearer"
    expires_in: int = ACCESS_TOKEN_LIFETIME_SECONDS
    obtained_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if not self.access_token:
            raise OAuthError("OAUTH_NO_ACCESS_TOKEN")
        if not self.refresh_token:
            raise OAuthError("OAUTH_NO_REFRESH_TOKEN")
        if self.expires_in <= 0:
            raise OAuthError("OAUTH_INVALID_EXPIRY")

    @property
    def expires_at(self) -> datetime:
        moment = self.obtained_at
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment + timedelta(seconds=int(self.expires_in))

    def is_expired(self, *, leeway_seconds: int = 300, now: datetime | None = None) -> bool:
        """True when the token is expired (or about to be, with ``leeway``)."""

        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return current >= self.expires_at - timedelta(seconds=max(0, leeway_seconds))

    def to_credentials(self) -> dict[str, str]:
        """Fields to merge into the account's encrypted credential blob."""

        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "token_type": self.token_type or "bearer",
            "expires_at": self.expires_at.isoformat(),
        }

    def masked(self) -> dict[str, Any]:
        """Safe status for the console: shape and expiry, never the values."""

        return {
            "present": True,
            "token_type": self.token_type or "bearer",
            "expires_at": self.expires_at.isoformat(),
            "expires_in_seconds": int(self.expires_in),
            "expired": self.is_expired(leeway_seconds=0),
        }


def _clean(value: str, *, name: str, limit: int = 4096) -> str:
    text = (value or "").strip()
    if not text:
        raise OAuthError(f"OAUTH_{name.upper()}_MISSING")
    if len(text) > limit:
        raise OAuthError(f"OAUTH_{name.upper()}_TOO_LONG")
    if any(character.isspace() for character in text):
        raise OAuthError(f"OAUTH_{name.upper()}_INVALID")
    return text


class CTraderOAuth:
    """Authorisation URL, code exchange and refresh for one application."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_uri: str = "",
        *,
        client: httpx.Client | None = None,
        timeout: float = 20.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.client_id = _clean(client_id, name="client_id", limit=128)
        # The secret is held but never rendered: ``repr`` is overridden below.
        self._client_secret = _clean(client_secret, name="client_secret", limit=256)
        self.redirect_uri = (redirect_uri or "").strip()
        self._timeout = float(timeout)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._client = client
        self.requests = 0

    def __repr__(self) -> str:  # pragma: no cover - defensive
        return f"CTraderOAuth(client_id={self.client_id!r}, redirect_uri={self.redirect_uri!r})"

    def application_credentials(self) -> dict[str, str]:
        """The application identity, for storage beside an account's tokens.

        It is the *application*, not the account, so persisting it per account
        is safe and keeps a later refresh independent of the environment.
        """

        return {"client_id": self.client_id, "client_secret": self._client_secret}

    @classmethod
    def from_settings(cls, config=None) -> "CTraderOAuth":
        from app.config import settings as deployment

        cfg = config or deployment
        client_id = (cfg.ctrader_client_id or "").strip()
        client_secret = cfg.ctrader_client_secret.get_secret_value().strip()
        missing = [
            name
            for name, value in (("client_id", client_id), ("client_secret", client_secret))
            if not value
        ]
        if missing:
            raise OAuthError(
                "OAUTH_CLIENT_NOT_CONFIGURED",
                "set CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET in the deployment",
            )
        return cls(
            client_id,
            client_secret,
            redirect_uri=(cfg.ctrader_oauth_redirect_uri or "").strip(),
        )

    # --- authorisation ------------------------------------------------
    def authorisation_url(
        self,
        *,
        scope: str = DEFAULT_SCOPE,
        state: str | None = None,
        redirect_uri: str | None = None,
    ) -> str:
        """The URL an operator opens to grant this application access.

        ``scope`` is ``trading`` for full account access or ``accounts`` for
        read-only account data.  ``state`` is included when supplied; some
        providers do not echo it, which is why the API also accepts a manual
        code exchange that does not depend on it.
        """

        chosen_scope = (scope or DEFAULT_SCOPE).strip().lower()
        if chosen_scope not in SCOPES:
            raise OAuthError(
                "OAUTH_SCOPE_INVALID", f"scope must be one of {SCOPES}"
            )
        target = (redirect_uri or self.redirect_uri or "").strip()
        if not target:
            raise OAuthError(
                "OAUTH_REDIRECT_URI_MISSING",
                "register a redirect URI on the cTrader portal and set "
                "CTRADER_OAUTH_REDIRECT_URI",
            )
        params: dict[str, str] = {
            "client_id": self.client_id,
            "redirect_uri": target,
            "scope": chosen_scope,
            "product": "web",
        }
        if state:
            params["state"] = state
        return f"{AUTHORISATION_URL}?{urlencode(params)}"

    # --- token endpoint ------------------------------------------------
    def _post(self, params: Mapping[str, str]) -> TokenSet:
        """Call the token endpoint and parse the documented response."""

        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        self.requests += 1
        try:
            if self._client is None:
                with httpx.Client(timeout=self._timeout) as client:
                    response = client.post(TOKEN_URL, params=dict(params), headers=headers)
            else:
                response = self._client.post(
                    TOKEN_URL, params=dict(params), headers=headers
                )
        except httpx.HTTPError as exc:
            # Never include the URL: it carries the client secret and the code.
            raise OAuthError(
                "OAUTH_TRANSPORT_ERROR", type(exc).__name__
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise OAuthError(
                "OAUTH_MALFORMED_RESPONSE",
                f"the token endpoint returned {response.status_code} without JSON",
            ) from exc
        if not isinstance(body, dict):
            raise OAuthError("OAUTH_MALFORMED_RESPONSE", "token response is not an object")

        provider_error = str(body.get("errorCode") or "").strip()
        if provider_error:
            raise OAuthError(
                provider_error, str(body.get("description") or "")[:240]
            )
        if response.status_code >= 400:
            raise OAuthError(
                f"OAUTH_HTTP_{response.status_code}",
                str(body.get("error") or body.get("description") or "")[:240],
            )

        access_token = str(body.get("accessToken") or "").strip()
        refresh_token = str(body.get("refreshToken") or "").strip()
        if not access_token or not refresh_token:
            raise OAuthError(
                "OAUTH_MALFORMED_RESPONSE",
                "the token response did not contain both accessToken and refreshToken",
            )
        try:
            expires_in = int(body.get("expiresIn") or ACCESS_TOKEN_LIFETIME_SECONDS)
        except (TypeError, ValueError):
            expires_in = ACCESS_TOKEN_LIFETIME_SECONDS
        # Spotware documents seconds; a millisecond value would be absurdly
        # large, so it is handled explicitly rather than silently truncating.
        if expires_in > 10_000_000:
            expires_in = expires_in // 1000
        return TokenSet(
            access_token=access_token,
            refresh_token=refresh_token,
            token_type=str(body.get("tokenType") or "bearer"),
            expires_in=expires_in,
            obtained_at=self._clock(),
        )

    def exchange_code(self, code: str, *, redirect_uri: str | None = None) -> TokenSet:
        """Exchange a one-minute authorisation code for a token pair."""

        value = _clean(code, name="code")
        target = (redirect_uri or self.redirect_uri or "").strip()
        if not target:
            raise OAuthError(
                "OAUTH_REDIRECT_URI_MISSING",
                "the redirect URI must match the one used for the authorisation",
            )
        return self._post(
            {
                "grant_type": "authorization_code",
                "code": value,
                "redirect_uri": target,
                "client_id": self.client_id,
                "client_secret": self._client_secret,
            }
        )

    def refresh(self, refresh_token: str) -> TokenSet:
        """Trade a refresh token for a new pair (the old one is invalidated)."""

        value = _clean(refresh_token, name="refresh_token")
        return self._post(
            {
                "grant_type": "refresh_token",
                "refresh_token": value,
                "client_id": self.client_id,
                "client_secret": self._client_secret,
            }
        )
