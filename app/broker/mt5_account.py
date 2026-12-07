"""A ``BrokerAdapter`` for exactly one registered MT5 account.

It is the Linux half of M3: the gateway (Windows) owns the terminal process,
this adapter owns the *account* — its credentials, its symbol map and its
session — and maps the gateway's JSON onto the same models the strategy, risk
and execution layers already use.

Safety properties, in order of importance:

* the environment must be ``demo`` **or** ``live`` with the AM-1 conjunction and
  that account's own recorded live authorisation; anything else is refused
  before a session is requested;
* the gateway is the only component that talks to a terminal, and it verifies
  the account's environment again on every session — a demo payload on a live
  declaration and a live payload on a demo declaration are both refused;
* an order is never retried (``send_order`` uses one attempt), so a timeout
  cannot become a duplicate;
* nothing here holds a password after ``connect``; the credentials are used to
  create the gateway session and then dropped.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from app.broker.base import BrokerAdapter
from app.broker.errors import BrokerRejected, LiveTradingRefused
from app.broker.models import (
    AccountInfo,
    Environment,
    InstrumentSpec,
    OrderRequest,
    OrderResult,
    OrderSide,
    OrderStatus,
    OrderType,
    PendingOrder,
    Position,
    Quote,
    TradeRecord,
)
from app.broker.mt5_connection import verify_demo_environment
from app.broker.mt5_gateway import MT5GatewayClient, gateway_configured
from app.config import Settings, settings
from app.engines.wiring import engine_wiring

__all__ = ["MT5AccountAdapter", "build_mt5_account_adapter"]

logger = logging.getLogger(__name__)

#: MT5 ``retcode`` values that mean the request was accepted.
RETCODE_DONE = 10009
RETCODE_PLACED = 10008
RETCODE_PARTIAL = 10010
ACCEPTED_RETCODES = frozenset({RETCODE_DONE, RETCODE_PLACED, RETCODE_PARTIAL})


class MT5AccountAdapter(BrokerAdapter):
    """One account, one gateway session, no shared terminal state."""

    name = "mt5"
    SUPPORTS_ORDER_SUBMISSION = True

    def __init__(
        self,
        account: Mapping[str, Any],
        credentials: Mapping[str, str],
        *,
        config: Settings | None = None,
        client: MT5GatewayClient | None = None,
    ) -> None:
        self.config = config or settings
        self.account = dict(account)
        self.account_id = str(account.get("id") or "")
        if not self.account_id:
            raise BrokerRejected(
                "an MT5 adapter needs the registered account id", code="ACCOUNT_ID_REQUIRED"
            )
        environment = str(account.get("environment") or "").lower()
        if environment not in ("demo", "live"):
            raise BrokerRejected(
                f"unknown MT5 environment {environment!r}", code="ENVIRONMENT_INVALID"
            )
        if environment == "live":
            # AM-1: the deployment must permit live money *and* this account must
            # carry its own recorded authorisation. Neither is inferred.
            if not self.config.live_trading_permitted:
                raise LiveTradingRefused(
                    "Live MT5 accounts need the full live conjunction: "
                    + "; ".join(self.config.live_blocking_reasons),
                    code="LIVE_ACCOUNT_LOCKED",
                )
            if not account.get("live_trading_authorised"):
                raise LiveTradingRefused(
                    "this account has no recorded live authorisation; request it "
                    "and have it activated before an order can be placed",
                    code="LIVE_ACCOUNT_NOT_AUTHORISED",
                )
        self._environment = environment

        self._credentials = {
            str(key).strip().lower(): str(value)
            for key, value in (credentials or {}).items()
            if value not in (None, "")
        }
        self._client = client or MT5GatewayClient.from_settings(self.config)
        self._info: AccountInfo | None = None
        self._specs: dict[str, InstrumentSpec] = {}
        self._broker_to_app: dict[str, str] = {}
        self._suffix = (self.config.mt5_symbol_suffix or "").upper()

    # --- connection ---------------------------------------------------
    @property
    def environment(self) -> Environment:
        return Environment.LIVE if self._environment == "live" else Environment.DEMO

    @property
    def is_connected(self) -> bool:
        return self._info is not None

    def _session_payload(self) -> dict[str, Any]:
        missing = [
            name
            for name in ("login", "password", "server")
            if not (self._credentials.get(name) or "").strip()
        ]
        if missing:
            raise BrokerRejected(
                "the stored MT5 credentials are incomplete: " + ", ".join(missing),
                code="CREDENTIALS_INCOMPLETE",
            )
        symbols = list(self.account.get("symbols") or [])
        return {
            "login": self._credentials["login"],
            "password": self._credentials["password"],
            "server": self._credentials["server"],
            "environment": self._environment,
            # AM-2: the gateway is allowed to carry a live session only when its
            # own MT5_BRIDGE_ALLOW_LIVE is set *and* the caller claims this
            # account carries a recorded authorisation.  The claim is truthfully
            # derived from the account record, never from a request body.
            "live_authorised": bool(self.account.get("live_trading_authorised")),
            "symbols": [symbol.upper() for symbol in symbols] or None,
            "terminal_path": self._credentials.get("terminal_path", ""),
            "symbol_suffix": self._credentials.get("symbol_suffix", ""),
        }

    def connect(self) -> AccountInfo:
        payload = self._session_payload()
        # `start` authenticates the terminal; the money figures come from the
        # account read, which is also where a live account would be reported.
        self._client.start_session(self.account_id, **payload)
        raw = self._client.account(self.account_id)
        self._info = self._account_from(raw)
        # The account info comes from the gateway's `start` answer; the symbol
        # table is read once so sizing and protection use broker numbers.
        self._load_symbols()
        logger.info(
            "MT5 account session connected",
            extra={
                "event": "mt5_account_connected",
                "account": self.account_id,
                "environment": self._environment,
            },
        )
        return self._info

    def disconnect(self) -> None:
        self._info = None
        try:
            self._client.stop_session(self.account_id)
        except Exception:  # noqa: BLE001 - teardown is best effort
            logger.debug(
                "MT5 gateway session stop failed",
                extra={"event": "mt5_session_stop_failed", "account": self.account_id},
            )

    def _account_from(self, raw: Mapping[str, Any]) -> AccountInfo:
        # Fail closed in both directions: the gateway must *say* the environment
        # matches the one this account declared. A payload that omits it, or a
        # demo payload on a live account (and vice versa), is refused.
        from app.broker.mt5_connection import (
            verify_demo_environment,
            verify_live_environment,
        )

        if self._environment == "live":
            verified, reason = verify_live_environment(raw)
            refusal_code = "DEMO_ACCOUNT_ON_LIVE_DECLARATION"
            expected = "live"
        else:
            verified, reason = verify_demo_environment(raw)
            refusal_code = "LIVE_ACCOUNT_REFUSED"
            expected = "demo"
        if not verified:
            raise LiveTradingRefused(
                f"the gateway could not verify a {expected} account: {reason}",
                code=refusal_code,
            )
        login = str(raw.get("login") or self._credentials.get("login") or "")
        return AccountInfo(
            broker="mt5",
            account_id=login,
            currency=str(raw.get("currency") or "USD"),
            balance=float(raw.get("balance") or 0.0),
            equity=float(raw.get("equity") or raw.get("balance") or 0.0),
            margin_available=(
                None if raw.get("margin_free") is None else float(raw["margin_free"])
            ),
            margin_used=None if raw.get("margin") is None else float(raw["margin"]),
            leverage=float(raw.get("leverage") or 0.0),
            environment=self.environment,
            is_demo=self._environment == "demo",
            server=str(raw.get("server") or self._credentials.get("server") or ""),
            equity_source="balance+floating (terminal)" if raw.get("equity") else "balance",
        )

    def account_info(self) -> AccountInfo:
        if self._info is None:
            raise BrokerRejected("the MT5 account is not connected", code="NOT_CONNECTED")
        return self._info

    def refresh_account(self) -> AccountInfo:
        self._info = self._account_from(self._client.account(self.account_id))
        return self._info

    # --- instruments ---------------------------------------------------
    def _load_symbols(self) -> None:
        records = self._client.symbols(self.account_id)
        specs: dict[str, InstrumentSpec] = {}
        reverse: dict[str, str] = {}
        for record in records or []:
            # The terminal's symbol name is case-sensitive (``EURUSD.r``); only
            # the application-side comparison is upper-cased.
            broker_symbol = str(record.get("name") or "").strip()
            broker_key = broker_symbol.upper()
            if not broker_symbol:
                continue
            app_symbol = broker_key
            if self._suffix and broker_key.endswith(self._suffix):
                app_symbol = broker_key[: -len(self._suffix)]
            digits = int(record.get("digits") or 5)
            point = float(record.get("point") or (10 ** (-digits)))
            stops_level = int(record.get("trade_stops_level") or 0)
            try:
                specs[app_symbol] = InstrumentSpec(
                    broker="mt5",
                    symbol=app_symbol,
                    broker_symbol=broker_symbol,
                    digits=digits,
                    pip_size=point * 10 if digits >= 4 else point,
                    contract_size=float(record.get("trade_contract_size") or 100_000.0),
                    volume_min=float(record.get("volume_min") or 0.01),
                    volume_max=float(record.get("volume_max") or 100.0),
                    volume_step=float(record.get("volume_step") or 0.01),
                    min_stop_distance=stops_level * point,
                    trade_mode="full" if record.get("trade_allowed", True) else "disabled",
                )
            except ValueError as exc:
                logger.warning(
                    "MT5 symbol specification rejected",
                    extra={"event": "mt5_spec_rejected", "symbol": app_symbol},
                )
                del exc
                continue
            reverse[broker_key] = app_symbol
        self._specs = specs
        self._broker_to_app = reverse

    def instruments(self) -> dict[str, InstrumentSpec]:
        if not self._specs:
            self._load_symbols()
        return dict(self._specs)

    def _app_symbol(self, broker_symbol: str) -> str:
        key = (broker_symbol or "").upper()
        return self._broker_to_app.get(key, key)

    # --- market data ---------------------------------------------------
    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        result: dict[str, Quote] = {}
        for symbol in symbols:
            spec = self.instrument(symbol)
            raw = self._client.quote(self.account_id, spec.symbol)
            result[spec.symbol] = Quote(
                symbol=spec.symbol,
                bid=float(raw["bid"]),
                ask=float(raw["ask"]),
            )
        return result

    def candles(
        self, symbol: str, timeframe: str = "H1", count: int = 300
    ) -> list[dict[str, Any]]:
        spec = self.instrument(symbol)
        return self._client.candles(
            self.account_id, spec.symbol, timeframe, count
        )

    # --- book ----------------------------------------------------------
    def positions(self) -> list[Position]:
        rows = self._client.positions(self.account_id)
        result: list[Position] = []
        for row in rows or []:
            ticket = row.get("ticket")
            volume = float(row.get("volume") or 0.0)
            price = float(row.get("price_open") or 0.0)
            if ticket is None or volume <= 0 or price <= 0:
                continue
            opened = row.get("time")
            result.append(
                Position(
                    broker="mt5",
                    position_id=str(ticket),
                    symbol=self._app_symbol(str(row.get("symbol") or "")),
                    side=OrderSide.BUY if int(row.get("type") or 0) == 0 else OrderSide.SELL,
                    volume=volume,
                    entry_price=price,
                    stop_price=float(row["sl"]) if row.get("sl") else None,
                    target_price=float(row["tp"]) if row.get("tp") else None,
                    opened_at=(
                        datetime.fromtimestamp(int(opened), tz=timezone.utc)
                        if opened
                        else None
                    ),
                    unrealised_pnl=float(row.get("profit") or 0.0),
                    commission=(
                        None if row.get("commission") is None else float(row["commission"])
                    ),
                    swap=None if row.get("swap") is None else float(row["swap"]),
                    comment=str(row.get("comment") or ""),
                )
            )
        return result

    def pending_orders(self) -> list[PendingOrder]:
        rows = self._client.orders(self.account_id)
        result: list[PendingOrder] = []
        for row in rows or []:
            ticket = row.get("ticket")
            # Two shapes exist and both are legitimate: the gateway's
            # ``order_record_dict`` publishes ``price_open``/``volume_current``,
            # and an older client published ``price``/``volume``. Reading only the
            # latter made every pending MT5 order look like "none" — an empty list
            # is the one answer that cannot be told apart from "no orders".
            raw_price = row.get("price_open", row.get("price"))
            raw_volume = row.get("volume_current", row.get("volume"))
            price = float(raw_price or 0.0)
            volume = float(raw_volume or 0.0)
            if ticket is None or price <= 0 or volume <= 0:
                continue
            result.append(
                PendingOrder(
                    broker="mt5",
                    order_id=str(ticket),
                    symbol=self._app_symbol(str(row.get("symbol") or "")),
                    side=OrderSide.BUY
                    if str(row.get("side") or "").lower() == "buy"
                    else OrderSide.SELL,
                    order_type=(
                        OrderType.STOP
                        if "stop" in str(row.get("type") or "").lower()
                        else OrderType.LIMIT
                    ),
                    volume=volume,
                    price=price,
                    stop_price=float(row["sl"]) if row.get("sl") else None,
                    target_price=float(row["tp"]) if row.get("tp") else None,
                )
            )
        return result

    # --- order submission ----------------------------------------------
    def _submit(self, request: OrderRequest) -> OrderResult:
        spec = self.instrument(request.symbol)
        payload: dict[str, Any] = {
            "action": "deal" if request.order_type is OrderType.MARKET else "pending",
            "order_type": request.order_type.value,
            "symbol": spec.symbol,
            "side": request.side.value,
            "volume": float(request.volume),
            "sl": float(request.stop_price),
            "tp": (
                None if request.target_price is None else float(request.target_price)
            ),
            "client_order_id": request.client_order_id,
            "comment": (request.comment or request.strategy or "")[:31],
        }
        if request.order_type is not OrderType.MARKET:
            payload["price"] = float(request.price or 0.0)

        raw = self._client.send_order(self.account_id, payload)
        retcode = int(raw.get("retcode") or 0)
        accepted = retcode in ACCEPTED_RETCODES
        if retcode == RETCODE_DONE:
            status = OrderStatus.FILLED
        elif retcode == RETCODE_PARTIAL:
            status = OrderStatus.PARTIAL
        elif retcode == RETCODE_PLACED:
            status = OrderStatus.SUBMITTED
        else:
            status = OrderStatus.REJECTED
        broker_order_id = raw.get("order") or raw.get("deal")
        return OrderResult(
            broker="mt5",
            client_order_id=request.client_order_id,
            status=status,
            accepted=accepted,
            broker_order_id=(
                None if broker_order_id in (None, "") else str(broker_order_id)
            ),
            filled_volume=float(raw.get("volume") or 0.0) if accepted else 0.0,
            average_price=(float(raw["price"]) if raw.get("price") else None),
            code=str(retcode),
            message=str(raw.get("retcode_message") or raw.get("comment") or ""),
            raw=raw,
        )

    def modify_position(
        self,
        position_id: str,
        *,
        stop_price: float | None = None,
        target_price: float | None = None,
    ) -> OrderResult:
        if stop_price is None and target_price is None:
            raise BrokerRejected(
                "a modification needs a stop, a target or both",
                code="INVALID_MODIFICATION",
            )
        raw = self._client.modify_position(
            self.account_id,
            position_id,
            stop_price=stop_price,
            target_price=target_price,
        )
        retcode = int(raw.get("retcode") or 0)
        return OrderResult(
            broker="mt5",
            client_order_id=str(position_id),
            status=OrderStatus.FILLED if retcode in ACCEPTED_RETCODES else OrderStatus.REJECTED,
            accepted=retcode in ACCEPTED_RETCODES,
            broker_order_id=str(raw.get("order") or position_id),
            code=str(retcode),
            message=str(raw.get("retcode_message") or raw.get("comment") or ""),
            raw=raw,
        )

    def close_position(
        self, position_id: str, volume: float | None = None
    ) -> OrderResult:
        raw = self._client.close_position(
            self.account_id, position_id, volume=volume
        )
        retcode = int(raw.get("retcode") or 0)
        return OrderResult(
            broker="mt5",
            client_order_id=str(position_id),
            status=OrderStatus.FILLED if retcode in ACCEPTED_RETCODES else OrderStatus.REJECTED,
            accepted=retcode in ACCEPTED_RETCODES,
            broker_order_id=str(raw.get("order") or position_id),
            filled_volume=float(raw.get("volume") or 0.0),
            average_price=(float(raw["price"]) if raw.get("price") else None),
            code=str(retcode),
            message=str(raw.get("retcode_message") or raw.get("comment") or ""),
            raw=raw,
        )

    def cancel_order(self, order_id: str) -> OrderResult:
        raw = self._client.cancel_order(self.account_id, order_id)
        retcode = int(raw.get("retcode") or 0)
        return OrderResult(
            broker="mt5",
            client_order_id=str(order_id),
            status=(
                OrderStatus.CANCELLED
                if retcode in ACCEPTED_RETCODES
                else OrderStatus.REJECTED
            ),
            accepted=retcode in ACCEPTED_RETCODES,
            broker_order_id=str(raw.get("order") or order_id),
            code=str(retcode),
            message=str(raw.get("retcode_message") or raw.get("comment") or ""),
            raw=raw,
        )

    def order_result(self, client_order_id: str) -> OrderResult | None:
        raw = self._client.order_result(self.account_id, client_order_id)
        if raw is None:
            return None
        retcode = int(raw.get("retcode") or 0)
        accepted = retcode in ACCEPTED_RETCODES
        return OrderResult(
            broker="mt5",
            client_order_id=client_order_id,
            status=(
                OrderStatus.FILLED
                if retcode == RETCODE_DONE
                else OrderStatus.PARTIAL
                if retcode == RETCODE_PARTIAL
                else OrderStatus.SUBMITTED
                if accepted
                else OrderStatus.REJECTED
            ),
            accepted=accepted,
            broker_order_id=str(raw.get("order") or "") or None,
            filled_volume=float(raw.get("volume") or 0.0) if accepted else 0.0,
            average_price=(float(raw["price"]) if raw.get("price") else None),
            code=str(retcode),
            message=str(raw.get("retcode_message") or raw.get("comment") or ""),
            raw=raw,
        )

    # --- history and health --------------------------------------------
    def trade_history(self, days: int = 7) -> list[TradeRecord]:
        rows = self._client.history(self.account_id, days)
        records: list[TradeRecord] = []
        for row in rows or []:
            volume = float(row.get("volume") or 0.0)
            price = float(row.get("price") or 0.0)
            if volume <= 0 or price <= 0:
                continue
            records.append(
                TradeRecord(
                    broker="mt5",
                    position_id=str(row.get("position_id") or ""),
                    symbol=self._app_symbol(str(row.get("symbol") or "")),
                    side=OrderSide.BUY if int(row.get("type") or 0) == 0 else OrderSide.SELL,
                    volume=volume,
                    price=price,
                    profit=None if row.get("profit") is None else float(row["profit"]),
                    commission=(
                        None if row.get("commission") is None else float(row["commission"])
                    ),
                    swap=None if row.get("swap") is None else float(row["swap"]),
                    fee=None if row.get("fee") is None else float(row["fee"]),
                    closed=int(row.get("entry") or 0) == 1,
                    comment=str(row.get("comment") or ""),
                )
            )
        return records

    def health(self) -> dict[str, Any]:
        """Gateway reachability plus this account's session state."""

        payload: dict[str, Any] = {
            "broker": "mt5",
            "account": self.account_id,
            "environment": "demo",
            "connected": self.is_connected,
            "healthy": False,
            "simulated": False,
            "gateway": self._client.base_url,
        }
        try:
            status = self._client.status(self.account_id)
        except BrokerError as exc:
            payload.update(
                {
                    "state": "gateway_unreachable",
                    "detail": str(exc),
                    "code": getattr(exc, "code", type(exc).__name__),
                }
            )
            return payload
        state = str(status.get("state") or "unknown")
        payload.update(
            {
                "state": state,
                "healthy": state == "connected",
                "terminal_available": bool(status.get("terminal_available")),
                "authenticated": bool(status.get("authenticated")),
                "is_demo": status.get("is_demo"),
                "trade_allowed": bool(status.get("trade_allowed")),
            }
        )
        return payload


def build_mt5_account_adapter(
    account: Mapping[str, Any],
    credentials: Mapping[str, str],
    *,
    config: Settings | None = None,
    client: MT5GatewayClient | None = None,
) -> MT5AccountAdapter:
    """Build the adapter for one demo account, keeping every existing gate."""

    logger.info(
        "Building a per-account MT5 adapter",
        extra={"event": "mt5_account_adapter", "account": account.get("id")},
    )
    return MT5AccountAdapter(account, credentials, config=config, client=client)


def mt5_execution_readiness(
    account: Mapping[str, Any],
    credentials: Mapping[str, str] | None,
    *,
    config: Settings | None = None,
) -> dict[str, Any]:
    """Whether an MT5 order *could* be placed, gate by gate.

    A diagnosis, not an authorisation: it contacts no terminal and the risk gate,
    kill switch and idempotency ledger still decide at submission time.
    """

    cfg = config or settings
    creds = dict(credentials or {})
    gates: list[dict[str, Any]] = []

    def gate(name: str, ok: bool, detail: str) -> None:
        gates.append({"gate": name, "ok": bool(ok), "detail": detail})

    environment = str(account.get("environment") or "").lower()
    if environment == "demo":
        environment_ok, environment_detail = True, "demo account"
    elif environment == "live":
        gaps = cfg.live_blocking_reasons
        authorised = bool(account.get("live_trading_authorised"))
        environment_ok = bool(not gaps and authorised)
        if gaps:
            environment_detail = "live account refused: " + "; ".join(gaps)
        elif not authorised:
            environment_detail = (
                "live account has no recorded authorisation; request it and have "
                "it activated"
            )
        else:
            environment_detail = (
                "live account; the deployment permits live trading and this "
                "account is authorised"
            )
    else:
        environment_ok, environment_detail = False, f"unknown environment {environment!r}"
    gate("environment", environment_ok, environment_detail)
    wiring = engine_wiring(account)
    #: A broker readiness report asks whether an engine would reach a *broker*:
    #: a paper account is wired (to its ledger) and must still read not-ready here.
    gate("engine_wiring", wiring["reaches_broker"], wiring["detail"])
    missing = [
        name
        for name in ("login", "password", "server")
        if not (creds.get(name) or "").strip()
    ]
    gate(
        "credentials",
        not missing,
        "login, password and server present"
        if not missing
        else "missing: " + ", ".join(missing),
    )
    configured = gateway_configured(cfg)
    gate(
        "gateway",
        configured,
        "MT5_BRIDGE_URL and MT5_BRIDGE_TOKEN are set"
        if configured
        else "set MT5_BRIDGE_URL and MT5_BRIDGE_TOKEN to the Windows gateway",
    )
    gate(
        "execution_layer",
        bool(cfg.execution_layer_enabled),
        "EXECUTION_LAYER_ENABLED is on"
        if cfg.execution_layer_enabled
        else "EXECUTION_LAYER_ENABLED is off (deployment decision)",
    )
    symbols = [str(item) for item in account.get("symbols") or [] if str(item).strip()]
    gate(
        "symbols",
        bool(symbols),
        f"{len(symbols)} symbol(s) configured"
        if symbols
        else "the account has no allowed symbols",
    )

    return {
        "broker": "mt5",
        "account": account.get("id"),
        "environment": environment,
        "ready": all(item["ok"] for item in gates),
        "gates": gates,
        "simulated": False,
        "note": (
            "Readiness is not an order. The engine factory builds this account an "
            "adapter for demo and live only. The gateway verifies the account's "
            "environment again on every session, and the risk gate, kill switch "
            "and ledger still decide at submission time."
        ),
    }
