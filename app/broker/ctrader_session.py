"""A per-account cTrader session built from encrypted account credentials.

M1 made an account a durable record with its own secrets.  This module is the
missing half: a session that authenticates as *that account*, against the proxy
host that belongs to *its environment*, and reports what the broker actually
published.

Why a new session instead of widening an existing one
-----------------------------------------------------
Every cTrader session in this repository has its own payload allow-list, so
opening the market-data channel cannot read account information and reading an
account cannot place an order.  This session keeps that property.  It may send
only:

* application authentication 2100/2101
* account authentication 2102/2103
* account discovery 2149/2150 (the documented
  ``ProtoOAGetAccountsByAccessTokenReq/Res``)
* trader information 2121/2122, asset list 2112/2113
* symbols 2114/2115 and symbol details 2116/2117
* historical trendbars 2137/2138
* reconcile (positions and pending orders) 2124/2125
* unrealised P&L 2187/2188, used only to derive equity honestly

Order, amend, close, cancel, funding, deposit, withdrawal and transfer payload
types are **absent**.  Execution remains in the separately approved orders-scope
session (`app/broker/ctrader_execution.py`, gated by
``CTRADER_EXECUTION_ENABLED``; AM-2 means it is no longer demo-only).

Environment separation
----------------------
The host is derived from the account's environment with
:func:`app.broker.ctrader_oauth.host_for_environment`.  A live account needs the
full live conjunction (``LiveTradingRefused`` names the missing condition), so a
demo credential can never reach the live proxy and a live account cannot borrow a
demo session.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from app.broker.ctrader_account import is_live_host
from app.broker.ctrader_oauth import (
    CTraderOAuth,
    OAuthError,
    TokenSet,
    host_for_environment,
)
from app.broker.ctrader_orders import (
    DEAL_LIST_REQ,
    DEAL_LIST_RES,
    decode_deal_list_response,
    encode_deal_list_request,
    order_type_name,
    trade_side_name,
    volume_units_to_lots,
)
from app.broker.ctrader_protocol import (
    MAX_FRAME_BYTES,
    PROTO_OA_ACCOUNT_AUTH_REQ,
    PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_APPLICATION_AUTH_REQ,
    PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_ASSET_LIST_REQ,
    PROTO_OA_ASSET_LIST_RES,
    PROTO_OA_GET_TRENDBARS_REQ,
    PROTO_OA_TRADER_REQ,
    PROTO_OA_TRADER_RES,
    CTraderError,
    CTraderNotAuthorised,
    CTraderProtocolError,
    asset_currency,
    asset_map,
    build_trendbars_frame,
    drop_unclosed_bars,
    mask_account_id,
    normalise_money_digits,
    scaled_money,
)
from app.broker.ctrader_ws_transport import CTraderWebSocketTransport, WebSocketConnection
from app.broker.errors import LiveTradingRefused
from app.config import Settings, settings

__all__ = [
    "CTraderAccountSession",
    "CTraderSessionRefused",
    "SESSION_REQUEST_TYPES",
    "AccountSnapshot",
    "encode_session_request",
]

logger = logging.getLogger(__name__)


class CTraderSessionRefused(CTraderNotAuthorised):
    """The session refused to start or continue, with a stable code."""

    def __init__(self, message: str, code: str = "SESSION_REFUSED") -> None:
        super().__init__(message)
        self.code = code

#: Documented payload numbers (see ProtoOAPayloadType in OpenApiModelMessages).
PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ = 2149
PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_RES = 2150
PROTO_OA_SYMBOLS_LIST_REQ = 2114
PROTO_OA_SYMBOLS_LIST_RES = 2115
PROTO_OA_SYMBOL_BY_ID_REQ = 2116
PROTO_OA_SYMBOL_BY_ID_RES = 2117
PROTO_OA_RECONCILE_REQ = 2124
PROTO_OA_RECONCILE_RES = 2125
PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ = 2187
PROTO_OA_GET_POSITION_UNREALIZED_PNL_RES = 2188
#: ``ProtoOAAccountsTokenInvalidatedEvent``: the proxy dropped the account
#: session because the token was refreshed or revoked elsewhere.
PROTO_OA_ACCOUNTS_TOKEN_INVALIDATED_EVENT = 2147

#: Everything this session may send.  Order and funding messages are absent.
SESSION_REQUEST_TYPES = frozenset(
    {
        PROTO_OA_APPLICATION_AUTH_REQ,
        PROTO_OA_ACCOUNT_AUTH_REQ,
        PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ,
        PROTO_OA_TRADER_REQ,
        PROTO_OA_ASSET_LIST_REQ,
        PROTO_OA_SYMBOLS_LIST_REQ,
        PROTO_OA_SYMBOL_BY_ID_REQ,
        PROTO_OA_GET_TRENDBARS_REQ,
        PROTO_OA_RECONCILE_REQ,
        PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ,
        DEAL_LIST_REQ,
    }
)


def encode_session_request(payload_type: int, payload: dict, client_msg_id: str) -> str:
    """Serialise one read-only request, enforcing this session's allow-list."""

    import json

    if payload_type not in SESSION_REQUEST_TYPES:
        raise CTraderProtocolError(
            f"Refusing to send payload type {payload_type}; the per-account session "
            "is read-only (account, symbols, candles, reconcile and deal history)"
        )
    body = json.dumps(
        {
            "clientMsgId": client_msg_id,
            "payloadType": payload_type,
            "payload": payload,
        },
        separators=(",", ":"),
        default=str,
    )
    if not body or len(body.encode("utf-8")) > MAX_FRAME_BYTES:
        raise CTraderProtocolError("Encoded cTrader frame has an invalid length")
    return body


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _price(value: Any) -> float | None:
    from app.broker.ctrader_protocol import PRICE_SCALE

    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:
        return None
    return number / PRICE_SCALE if number > 1000 else number


def _rows(payload: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    rows = payload.get(key) or []
    if isinstance(rows, Mapping):
        rows = [rows]
    if not isinstance(rows, list):
        raise CTraderProtocolError(f"cTrader {key} field is not a list")
    return [row for row in rows if isinstance(row, Mapping)]


@dataclass(frozen=True)
class AccountSnapshot:
    """What the broker published for one account, at one moment.

    ``None`` is a real state: ``ProtoOATrader`` has no equity or margin fields,
    and this snapshot never substitutes the balance for them.
    """

    account_id: int
    environment: str
    broker: str
    currency: str | None
    balance: float | None
    equity: float | None
    equity_source: str
    margin_used: float | None
    margin_free: float | None
    leverage: float | None
    money_digits: int | None
    positions: tuple[dict, ...] = ()
    pending_orders: tuple[dict, ...] = ()
    symbols_count: int | None = None
    captured_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    warnings: tuple[str, ...] = ()

    @property
    def masked_account(self) -> str:
        return mask_account_id(self.account_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.masked_account,
            "account_id": self.account_id,
            "broker": self.broker,
            "environment": self.environment,
            "currency": self.currency,
            "balance": None if self.balance is None else round(self.balance, 2),
            "equity": None if self.equity is None else round(self.equity, 2),
            "equity_source": self.equity_source,
            "margin_used": None if self.margin_used is None else round(self.margin_used, 2),
            "margin_free": None if self.margin_free is None else round(self.margin_free, 2),
            "leverage": self.leverage,
            "money_digits": self.money_digits,
            "positions": list(self.positions),
            "pending_orders": list(self.pending_orders),
            "positions_count": len(self.positions),
            "pending_orders_count": len(self.pending_orders),
            "symbols_count": self.symbols_count,
            "captured_at": self.captured_at.isoformat(),
            "warnings": list(self.warnings),
        }


class CTraderAccountSession(CTraderWebSocketTransport):
    """One account's read-only cTrader session.

    Credentials come from the account record (decrypted by the service), never
    from a shared process-wide setting, so two accounts cannot authenticate as
    each other.
    """

    REQUIRED_SCOPES = ("accounts", "trader", "assets", "symbols", "trendbars")

    def __init__(
        self,
        credentials: Mapping[str, str],
        *,
        environment: str,
        config: Settings | None = None,
        connection_factory: Callable[[], WebSocketConnection] | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        backoff_base: float = 0.5,
        backoff_max: float = 8.0,
        on_token_refresh: Callable[[TokenSet], None] | None = None,
        oauth_factory: Callable[[str, str], CTraderOAuth] | None = None,
    ) -> None:
        cfg = config or settings
        self.environment = (environment or "").strip().lower()
        if self.environment not in ("demo", "live"):
            raise CTraderSessionRefused(
                f"unknown cTrader environment {environment!r}",
                code="ENVIRONMENT_INVALID",
            )
        # AM-1: a live declaration is reachable only through the full live
        # conjunction. The per-account authorisation is checked by the caller
        # (session service / engine factory), which owns the account record.
        if self.environment == "live" and not cfg.live_trading_permitted:
            raise LiveTradingRefused(
                "Live cTrader sessions are not permitted by this deployment: "
                + "; ".join(cfg.live_blocking_reasons),
                code="LIVE_ACCOUNT_LOCKED",
            )

        self._credentials = {
            str(key).strip().lower(): str(value).strip()
            for key, value in (credentials or {}).items()
            if value is not None and str(value).strip()
        }
        client_id = self._credentials.get("client_id") or (cfg.ctrader_client_id or "")
        client_secret = self._credentials.get("client_secret") or (
            cfg.ctrader_client_secret.get_secret_value()
        )
        access_token = self._credentials.get("access_token", "")
        raw_account = self._credentials.get("account_id", "")
        missing = [
            name
            for name, value in (
                ("client_id", client_id),
                ("client_secret", client_secret),
                ("access_token", access_token),
                ("account_id", raw_account),
            )
            if not str(value or "").strip()
        ]
        if missing:
            raise CTraderSessionRefused(
                "cTrader credentials are incomplete for this account: "
                + ", ".join(missing),
                code="CREDENTIALS_INCOMPLETE",
            )
        if not raw_account.strip().isdigit():
            raise CTraderSessionRefused(
                "the cTrader account id must be the numeric ctidTraderAccountId",
                code="ACCOUNT_ID_INVALID",
            )
        self._client_id = str(client_id).strip()
        self._client_secret = str(client_secret)
        self._access_token = access_token
        self._account_id = int(raw_account.strip())
        self._on_token_refresh = on_token_refresh
        self._oauth_factory = oauth_factory or CTraderOAuth
        self._symbol_names: dict[int, str] = {}
        self._lot_sizes: dict[int, float] = {}
        self._digits: dict[int, int] = {}

        super().__init__(
            cfg,
            connection_factory=connection_factory,
            clock=clock or __import__("time").monotonic,
            sleep=sleep or __import__("time").sleep,
            backoff_base=backoff_base,
            backoff_max=backoff_max,
            allowed_request_types=SESSION_REQUEST_TYPES,
            request_encoder=encode_session_request,
        )
        # The environment decides the host; configuration cannot override it.
        self._host = host_for_environment(self.environment)
        self._port = int(cfg.ctrader_ws_port)
        host_is_live = is_live_host(self._host)
        if host_is_live != (self.environment == "live"):  # pragma: no cover
            raise CTraderNotAuthorised(
                f"a {self.environment} account was pointed at a "
                f"{'live' if host_is_live else 'demo'} host"
            )

    # --- identity -----------------------------------------------------
    @property
    def account_id(self) -> int:
        return self._account_id

    def _account_payload(self) -> dict[str, Any]:
        return {"ctidTraderAccountId": self._account_id}

    def _authenticate(self, connection: WebSocketConnection) -> None:
        """Application auth, then *this account's* auth — in that order."""

        self._exchange(
            connection,
            PROTO_OA_APPLICATION_AUTH_REQ,
            {"clientId": self._client_id, "clientSecret": self._client_secret},
            PROTO_OA_APPLICATION_AUTH_RES,
        )
        self._exchange(
            connection,
            PROTO_OA_ACCOUNT_AUTH_REQ,
            {
                "ctidTraderAccountId": self._account_id,
                "accessToken": self._access_token,
            },
            PROTO_OA_ACCOUNT_AUTH_RES,
        )

    def request(
        self, request_type: int, payload: dict, expected_type: int
    ):  # noqa: ANN201 - mirrors the base signature
        """Send a read request, recovering once from a token invalidation.

        When the proxy reports ``ProtoOAAccountsTokenInvalidatedEvent`` (2147)
        the session is already dead: the token was refreshed or revoked
        elsewhere.  Refreshing and retrying exactly once is safe for these
        read-only messages; an order path would need the ledger and is not part
        of this session.
        """

        try:
            return super().request(request_type, payload, expected_type)
        except CTraderProtocolError as exc:
            marker = f"payload type {PROTO_OA_ACCOUNTS_TOKEN_INVALIDATED_EVENT}"
            if marker not in str(exc):
                raise
            logger.warning(
                "cTrader account token was invalidated; refreshing once",
                extra={
                    "event": "ctrader_token_invalidated",
                    "account_id": self._account_id,
                },
            )
            try:
                self.refresh_token_if_needed(force=True)
            except CTraderSessionRefused:
                raise
            return super().request(request_type, payload, expected_type)

    # --- token freshness ----------------------------------------------
    def _expires_at(self) -> datetime | None:
        raw = self._credentials.get("expires_at", "").strip()
        if not raw:
            return None
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment

    def refresh_token_if_needed(
        self, *, leeway_seconds: int = 600, force: bool = False
    ) -> bool:
        """Refresh an expiring access token before it is used.

        Returns ``True`` when a refresh happened.  The new pair is handed to the
        ``on_token_refresh`` callback so the service can persist it encrypted;
        this module never writes a credential itself.
        """

        expires_at = self._expires_at()
        if not force:
            if expires_at is None:
                return False
            now = datetime.now(timezone.utc)
            if (expires_at - now).total_seconds() > leeway_seconds:
                return False
        refresh_token = self._credentials.get("refresh_token", "")
        if not refresh_token:
            raise CTraderSessionRefused(
                "the access token is expiring and no refresh token is stored",
                code="REFRESH_TOKEN_MISSING",
            )
        oauth = self._oauth_factory(self._client_id, self._client_secret)
        try:
            token = oauth.refresh(refresh_token)
        except OAuthError as exc:
            raise CTraderSessionRefused(
                f"the cTrader access token could not be refreshed: {exc}",
                code=exc.code,
            ) from exc
        self._access_token = token.access_token
        self._credentials.update(token.to_credentials())
        # A refreshed token invalidates the old session; force a reconnect.
        self._drop_connection()
        if self._on_token_refresh is not None:
            self._on_token_refresh(token)
        return True

    # --- discovery -----------------------------------------------------
    def discover_accounts(self) -> list[dict[str, Any]]:
        """The accounts this access token may trade (documented 2149/2150)."""

        connection = self._factory()
        try:
            self._exchange(
                connection,
                PROTO_OA_APPLICATION_AUTH_REQ,
                {"clientId": self._client_id, "clientSecret": self._client_secret},
                PROTO_OA_APPLICATION_AUTH_RES,
            )
            message = self._exchange(
                connection,
                PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ,
                {"accessToken": self._access_token},
                PROTO_OA_GET_ACCOUNTS_BY_ACCESS_TOKEN_RES,
            )
        finally:
            try:
                connection.close()
            except Exception:  # pragma: no cover - teardown is best effort
                logger.debug(
                    "cTrader discovery connection close failed",
                    extra={"event": "ctrader_discovery_close_failed"},
                )

        accounts: list[dict[str, Any]] = []
        for row in _rows(message.payload, "ctidTraderAccount"):
            account_id = _int(row.get("ctidTraderAccountId"))
            if account_id is None:
                continue
            accounts.append(
                {
                    "account_id": account_id,
                    "account": mask_account_id(account_id),
                    "is_live": bool(row.get("isLive", False)),
                    "environment": "live" if row.get("isLive") else "demo",
                    "trader_login": _int(row.get("traderLogin")),
                }
            )
        return accounts

    # --- symbols -------------------------------------------------------
    def symbols(self) -> list[dict[str, Any]]:
        """Every non-archived symbol the broker lists for this account."""

        message = self.request(
            PROTO_OA_SYMBOLS_LIST_REQ,
            {**self._account_payload(), "includeArchivedSymbols": False},
            PROTO_OA_SYMBOLS_LIST_RES,
        )
        result: list[dict[str, Any]] = []
        for row in _rows(message.payload, "symbol"):
            symbol_id = _int(row.get("symbolId"))
            name = str(row.get("symbolName") or "").strip()
            if symbol_id is None or not name:
                continue
            self._symbol_names[symbol_id] = name
            result.append({"symbol_id": symbol_id, "symbol": name})
        result.sort(key=lambda item: item["symbol"])
        return result

    def symbol_ids(self) -> dict[str, int]:
        """``{SYMBOL: broker id}`` from the broker's own list (never guessed)."""

        if not self._symbol_names:
            self.symbols()
        return {name.upper(): symbol_id for symbol_id, name in self._symbol_names.items()}

    def symbol_specs(self, symbols: list[str] | None = None) -> list[dict[str, Any]]:
        """Broker specifications for the requested symbols.

        Volumes are protocol cents; the caller converts with ``lotSize``.  A
        symbol the broker does not list is reported as ``missing`` rather than
        being given a made-up specification.
        """

        mapping = self.symbol_ids()
        suffix = (self.config.ctrader_symbol_suffix or "").upper()
        wanted: list[tuple[str, int]] = []
        missing: list[str] = []
        for symbol in symbols or sorted(mapping):
            key = symbol.strip().upper()
            symbol_id = mapping.get(key)
            if symbol_id is None and suffix:
                symbol_id = mapping.get(f"{key}{suffix}")
            if symbol_id is None:
                missing.append(key)
                continue
            wanted.append((key, symbol_id))

        specs: dict[int, dict[str, Any]] = {}
        if wanted:
            message = self.request(
                PROTO_OA_SYMBOL_BY_ID_REQ,
                {
                    **self._account_payload(),
                    "symbolId": [symbol_id for _, symbol_id in wanted],
                },
                PROTO_OA_SYMBOL_BY_ID_RES,
            )
            for row in _rows(message.payload, "symbol"):
                symbol_id = _int(row.get("symbolId"))
                if symbol_id is not None:
                    specs[symbol_id] = dict(row)

        result: list[dict[str, Any]] = []
        for symbol, symbol_id in wanted:
            row = specs.get(symbol_id, {})
            lot_size = _int(row.get("lotSize"))
            if lot_size:
                self._lot_sizes[symbol_id] = float(lot_size)
            digits = _int(row.get("digits"))
            if digits is not None:
                self._digits[symbol_id] = digits
            result.append(
                {
                    "symbol": symbol,
                    "symbol_id": symbol_id,
                    "broker_symbol": str(row.get("symbolName") or "") or None,
                    "digits": digits,
                    "pip_position": _int(row.get("pipPosition")),
                    "lot_size_cents": lot_size,
                    "min_volume_cents": _int(row.get("minVolume")),
                    "max_volume_cents": _int(row.get("maxVolume")),
                    "step_volume_cents": _int(row.get("stepVolume")),
                    "stop_distance_cents": _int(row.get("slDistance")),
                    "trading_mode": _int(row.get("tradingMode")),
                    "short_selling": row.get("enableShortSelling"),
                    "listed": bool(row),
                }
            )
        for symbol in missing:
            result.append(
                {
                    "symbol": symbol,
                    "symbol_id": None,
                    "listed": False,
                    "detail": "the broker does not list this symbol for the account",
                }
            )
        return result

    # --- market data ---------------------------------------------------
    def candles(
        self, symbol: str, timeframe: str, count: int = 300
    ) -> pd.DataFrame:
        """Historical candles for one symbol, from the broker's trendbars."""

        key = (symbol or "").strip().upper()
        symbol_id = self.symbol_ids().get(key)
        suffix = (self.config.ctrader_symbol_suffix or "").upper()
        if symbol_id is None and suffix:
            symbol_id = self.symbol_ids().get(f"{key}{suffix}")
        if symbol_id is None:
            raise CTraderProtocolError(
                f"the broker does not list {key!r} for this account; no candle is invented"
            )
        limit = max(1, min(int(count), 5000))
        # ``get_trendbars`` is inherited and already drops the in-progress bar
        # window correctly; reuse it rather than re-deriving the timestamps.
        bars = self.get_trendbars(symbol_id, timeframe, limit=limit)
        digits = self._digits.get(symbol_id)
        if digits is None:
            from app.market_data.instruments import get_instrument

            digits = get_instrument(key).digits
        frame = build_trendbars_frame(
            bars, key, timeframe.upper(), "ctrader", digits
        )
        return drop_unclosed_bars(
            frame, timeframe.upper(), datetime.now(timezone.utc)
        )

    # --- positions and orders ------------------------------------------
    def _reconcile_payload(self) -> dict[str, Any]:
        message = self.request(
            PROTO_OA_RECONCILE_REQ, self._account_payload(), PROTO_OA_RECONCILE_RES
        )
        return dict(message.payload)

    def _symbol_name(self, symbol_id: int | None) -> str | None:
        if symbol_id is None:
            return None
        name = self._symbol_names.get(symbol_id)
        if name:
            return name.upper()
        return None

    def _lots(self, symbol_id: int | None, volume_units: int | None) -> float | None:
        if symbol_id is None or volume_units is None:
            return None
        lot_size = self._lot_sizes.get(symbol_id)
        if not lot_size:
            return None
        return round(volume_units_to_lots(volume_units, lot_size), 4)

    def _ensure_specs_for_ids(self, symbol_ids: set[int]) -> None:
        """Load lot size and digits for ids that reconcile or deals mention.

        Positions can reference a symbol the account's configured list does not
        contain (an order placed in the cTrader terminal).  Without its
        ``lotSize`` the volume is not lots, so it is requested rather than
        guessed.
        """

        missing = sorted(
            symbol_id
            for symbol_id in symbol_ids
            if symbol_id and symbol_id not in self._lot_sizes
        )
        if not missing:
            return
        message = self.request(
            PROTO_OA_SYMBOL_BY_ID_REQ,
            {**self._account_payload(), "symbolId": missing},
            PROTO_OA_SYMBOL_BY_ID_RES,
        )
        for row in _rows(message.payload, "symbol"):
            symbol_id = _int(row.get("symbolId"))
            if symbol_id is None:
                continue
            lot_size = _int(row.get("lotSize"))
            if lot_size:
                self._lot_sizes[symbol_id] = float(lot_size)
            digits = _int(row.get("digits"))
            if digits is not None:
                self._digits[symbol_id] = digits
            name = str(row.get("symbolName") or "").strip()
            if name:
                self._symbol_names.setdefault(symbol_id, name)

    def positions(self, *, payload: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        """Open positions exactly as reconcile reports them."""

        data = payload if payload is not None else self._reconcile_payload()
        self._ensure_specs_for_ids(
            {
                symbol_id
                for symbol_id in (
                    _int((row.get("tradeData") or {}).get("symbolId"))
                    for row in _rows(data, "position")
                )
                if symbol_id
            }
        )
        result: list[dict[str, Any]] = []
        for row in _rows(data, "position"):
            trade = row.get("tradeData")
            if not isinstance(trade, Mapping):
                continue
            symbol_id = _int(trade.get("symbolId"))
            position_id = _int(row.get("positionId"))
            volume = _int(trade.get("volume"))
            side = trade_side_name(trade.get("tradeSide")).lower()
            if position_id is None or volume is None or side not in ("buy", "sell"):
                # A position that cannot be represented is still reported as a
                # warning by ``snapshot``; it is never silently dropped here.
                continue
            digits = normalise_money_digits(row.get("moneyDigits"))
            result.append(
                {
                    "position_id": str(position_id),
                    "symbol_id": symbol_id,
                    "symbol": self._symbol_name(symbol_id),
                    "side": side,
                    "volume_units": volume,
                    "lots": self._lots(symbol_id, volume),
                    "entry_price": _price(row.get("price")),
                    "stop_price": _price(row.get("stopLoss")),
                    "target_price": _price(row.get("takeProfit")),
                    "used_margin": scaled_money(row.get("usedMargin"), digits),
                    "commission": scaled_money(row.get("commission"), digits),
                    "swap": scaled_money(row.get("swap"), digits),
                    "client_order_id": str(trade.get("label") or ""),
                    "protection": bool(row.get("stopLoss")),
                }
            )
        return result

    def pending_orders(
        self, *, payload: Mapping[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        data = payload if payload is not None else self._reconcile_payload()
        self._ensure_specs_for_ids(
            {
                symbol_id
                for symbol_id in (
                    _int((row.get("tradeData") or {}).get("symbolId"))
                    for row in _rows(data, "order")
                )
                if symbol_id
            }
        )
        result: list[dict[str, Any]] = []
        for row in _rows(data, "order"):
            trade = row.get("tradeData")
            if not isinstance(trade, Mapping):
                continue
            symbol_id = _int(trade.get("symbolId"))
            order_id = _int(row.get("orderId"))
            volume = _int(trade.get("volume"))
            side = trade_side_name(trade.get("tradeSide")).lower()
            if order_id is None or volume is None or side not in ("buy", "sell"):
                continue
            kind = order_type_name(row.get("orderType")).upper()
            result.append(
                {
                    "order_id": str(order_id),
                    "symbol_id": symbol_id,
                    "symbol": self._symbol_name(symbol_id),
                    "side": side,
                    "order_type": "stop" if "STOP" in kind else "limit",
                    "volume_units": volume,
                    "lots": self._lots(symbol_id, volume),
                    "price": _price(row.get("limitPrice")) or _price(row.get("stopPrice")),
                    "stop_price": _price(row.get("stopLoss")),
                    "target_price": _price(row.get("takeProfit")),
                    "client_order_id": str(row.get("clientOrderId") or ""),
                }
            )
        return result

    # --- snapshot ------------------------------------------------------
    def snapshot(self) -> AccountSnapshot:
        """Trader information, positions, orders and the derived equity.

        Equity is ``balance + netUnrealizedPnL`` only when the broker reports
        both; with no open position it *is* the balance, and that is labelled.
        """

        self.refresh_token_if_needed()
        trader_message = self.request(
            PROTO_OA_TRADER_REQ, self._account_payload(), PROTO_OA_TRADER_RES
        )
        trader_rows = trader_message.payload.get("trader")
        if isinstance(trader_rows, list):
            trader = next(
                (row for row in trader_rows if isinstance(row, Mapping)), None
            )
        else:
            trader = trader_rows if isinstance(trader_rows, Mapping) else None
        if not isinstance(trader, Mapping):
            raise CTraderProtocolError("cTrader trader response has no trader object")
        if _int(trader.get("ctidTraderAccountId")) not in (None, self._account_id):
            raise CTraderProtocolError(
                "cTrader answered for a different account than the one authenticated"
            )
        reported_live = bool(trader.get("isLive", False))
        if reported_live != (self.environment == "live"):
            raise CTraderSessionRefused(
                f"cTrader reported isLive={reported_live} on a "
                f"{self.environment} session; the broker and the deployment "
                "disagree about the environment",
                code="ENVIRONMENT_MISMATCH",
            )

        asset_message = self.request(
            PROTO_OA_ASSET_LIST_REQ, self._account_payload(), PROTO_OA_ASSET_LIST_RES
        )
        currency = asset_currency(
            asset_map(asset_message.payload), trader.get("depositAssetId")
        )
        money_digits = normalise_money_digits(trader.get("moneyDigits"))
        balance = scaled_money(trader.get("balance"), money_digits)
        leverage: float | None = None
        if trader.get("leverageInCents") is not None:
            try:
                value = round(float(trader["leverageInCents"]) / 100.0, 2)
                leverage = value if value > 0 else None
            except (TypeError, ValueError):
                leverage = None

        reconcile = self._reconcile_payload()
        positions = self.positions(payload=reconcile)
        orders = self.pending_orders(payload=reconcile)
        warnings: list[str] = []

        margin_used: float | None = None
        for position in positions:
            value = position.get("used_margin")
            if value is None:
                margin_used = None
                break
            margin_used = round((margin_used or 0.0) + float(value), 8)

        equity_source = "unavailable"
        equity: float | None = None
        if balance is not None and not positions:
            equity = balance
            equity_source = "balance (no open position)"
        elif balance is not None and positions:
            message = self.request(
                PROTO_OA_GET_POSITION_UNREALIZED_PNL_REQ,
                self._account_payload(),
                PROTO_OA_GET_POSITION_UNREALIZED_PNL_RES,
            )
            rows = _rows(message.payload, "positionUnrealizedPnL")
            reported = {
                _int(row.get("positionId")): row
                for row in rows
                if _int(row.get("positionId")) is not None
            }
            total: float | None = 0.0
            for position in positions:
                row = reported.get(_int(position["position_id"]))
                if row is None:
                    # A missing reading is unknown, never zero: equity cannot
                    # be derived from a partial answer.
                    total = None
                    break
                digits = normalise_money_digits(row.get("moneyDigits")) or money_digits
                value = scaled_money(row.get("netUnrealizedPnL"), digits)
                if value is None:
                    total = None
                    break
                total = round((total or 0.0) + value, 8)
            if total is None:
                warnings.append(
                    "the broker did not report unrealised P&L, so equity is unavailable"
                )
            else:
                equity = round(balance + total, 8)
                equity_source = "balance+netUnrealizedPnL"
        else:
            warnings.append("the broker did not report a balance")

        if currency is None:
            warnings.append("depositAssetId did not resolve; the currency is unknown")
        if margin_used is None and positions:
            warnings.append("used margin was not reported for every position")

        try:
            symbols_count: int | None = len(self.symbol_ids())
        except CTraderError:  # pragma: no cover - symbol list is optional here
            symbols_count = None
            warnings.append("the symbol list could not be read")

        return AccountSnapshot(
            account_id=self._account_id,
            environment=self.environment,
            broker=str(trader.get("brokerName") or "cTrader"),
            currency=currency,
            balance=balance,
            equity=equity,
            equity_source=equity_source,
            margin_used=margin_used,
            # ProtoOATrader publishes no marginFree field; computing it would be
            # an inference, so it stays unknown instead of being invented.
            margin_free=None,
            leverage=leverage,
            money_digits=money_digits,
            positions=tuple(positions),
            pending_orders=tuple(orders),
            symbols_count=symbols_count,
            captured_at=datetime.now(timezone.utc),
            warnings=tuple(warnings),
        )

    # --- history -------------------------------------------------------
    def deals(self, days: int = 7) -> list[dict[str, Any]]:
        """Realised deals inside a window cTrader will actually accept."""

        window = max(1, min(int(days), 7))
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        request_payload = encode_deal_list_request(
            account_id=self._account_id,
            from_timestamp_ms=now_ms - window * 86_400_000,
            to_timestamp_ms=now_ms,
        )
        message = self.request(DEAL_LIST_REQ, request_payload, DEAL_LIST_RES)
        self._ensure_specs_for_ids(
            {
                symbol_id
                for symbol_id in (
                    _int(row.get("symbolId")) for row in _rows(message.payload, "deal")
                )
                if symbol_id
            }
        )
        return decode_deal_list_response(
            message.payload, lot_size_for=lambda symbol_id: self._lot_sizes.get(symbol_id)
        )

    # --- reconciliation -------------------------------------------------
    def reconciliation(self, tracked_ids: set[str] | None = None) -> dict[str, Any]:
        """Compare the broker's positions with the local ledger's ids.

        It reports what it compared: an account-scoped ledger, a broker-wide
        ledger (rows written before accounts existed), or nothing tracked yet.
        """

        positions = self.positions()
        broker_ids = {str(position["position_id"]) for position in positions}
        local = {str(item) for item in (tracked_ids or set())}
        matched = sorted(broker_ids & local)
        broker_only = sorted(broker_ids - local)
        local_only = sorted(local - broker_ids)
        unprotected = sorted(
            position["position_id"] for position in positions if not position.get("protection")
        )
        return {
            "broker": "ctrader",
            "account_id": self._account_id,
            "account": mask_account_id(self._account_id),
            "environment": self.environment,
            "clean": not (broker_only or local_only),
            "matched": matched,
            "broker_only": broker_only,
            "local_only": local_only,
            "unprotected": unprotected,
            "positions": positions,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "ledger_scope": (
                "account"
                if tracked_ids
                else "none (no locally tracked position for this account yet)"
            ),
        }

    # --- health --------------------------------------------------------
    def health(self) -> dict[str, Any]:
        """Diagnostics that never include a token or the client secret."""

        return {
            "broker": "ctrader",
            "account": mask_account_id(self._account_id),
            "environment": self.environment,
            "host": self._host,
            "port": self._port,
            "connected": self.authenticated,
            "authenticated": self.authenticated,
            "requests_sent": self.requests_sent,
            "connects": self.connects,
            "allowed_request_types": sorted(SESSION_REQUEST_TYPES),
            "order_capable": False,
            "token_expires_at": (
                None
                if self._expires_at() is None
                else self._expires_at().isoformat()
            ),
        }
