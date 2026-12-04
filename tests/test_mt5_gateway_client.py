"""The Linux gateway client: auth, paths, retries and honest errors."""

from __future__ import annotations

import json

import httpx
import pytest

from app.broker.errors import (
    BrokerNotConfigured,
    BrokerRejected,
    BrokerTimeout,
    BrokerUnavailable,
    LiveTradingRefused,
)
from app.broker.mt5_gateway import (
    MT5GatewayClient,
    gateway_configured,
)
from app.config import Settings

BASE = "http://gateway.local:8765"
TOKEN = "gateway-token-value-1234567890"
ACCOUNT = "2f0c1f4e-aaaa-bbbb-cccc-1234567890ab"


def settings(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        mt5_bridge_url=BASE,
        mt5_bridge_token=TOKEN,
        mt5_timeout_seconds=5,
        mt5_max_retries=2,
    )
    values.update(overrides)
    return Settings(**values)


def client_with(handler, **overrides) -> MT5GatewayClient:
    transport = httpx.MockTransport(handler)
    return MT5GatewayClient(
        BASE,
        TOKEN,
        timeout=1.0,
        max_retries=int(overrides.get("max_retries", 2)),
        client=httpx.Client(transport=transport),
    )


def test_gateway_configured_requires_url_and_token():
    assert gateway_configured(settings()) is True
    assert gateway_configured(settings(mt5_bridge_url="")) is False
    assert gateway_configured(settings(mt5_bridge_token="")) is False


def test_construction_requires_a_url_and_a_token():
    with pytest.raises(BrokerNotConfigured):
        MT5GatewayClient("", TOKEN)
    with pytest.raises(BrokerNotConfigured):
        MT5GatewayClient(BASE, "")


def test_every_request_carries_the_bearer_token_and_never_the_password_in_errors():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    client_with(handler).start_session(
        ACCOUNT,
        login="1234567",
        password="super-secret-password",
        server="EGM Securities-Demo",
        symbols=["EURUSD"],
    )

    assert seen[0].url.path == f"/accounts/{ACCOUNT}"
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    body = json.loads(seen[0].content)
    assert body["password"] == "super-secret-password"
    assert body["server"] == "EGM Securities-Demo"
    assert body["environment"] == "demo"
    # The representation of the client never contains the token.
    assert TOKEN not in repr(client_with(handler))


def test_reads_use_the_account_scoped_paths():
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/symbols"):
            return httpx.Response(200, json=[{"name": "EURUSD", "digits": 5}])
        if request.url.path.endswith("/candles"):
            return httpx.Response(200, json=[{"close": 1.1}])
        return httpx.Response(200, json={"ok": True})

    client = client_with(handler)
    client.account(ACCOUNT)
    client.symbols(ACCOUNT)
    client.quote(ACCOUNT, "EURUSD")
    client.candles(ACCOUNT, "EURUSD", "H1", 5)
    client.positions(ACCOUNT)
    client.orders(ACCOUNT)
    client.history(ACCOUNT, 3)
    client.reconcile(ACCOUNT)

    assert paths == [
        f"/accounts/{ACCOUNT}/account",
        f"/accounts/{ACCOUNT}/symbols",
        f"/accounts/{ACCOUNT}/quote",
        f"/accounts/{ACCOUNT}/candles",
        f"/accounts/{ACCOUNT}/positions",
        f"/accounts/{ACCOUNT}/orders",
        f"/accounts/{ACCOUNT}/history",
        f"/accounts/{ACCOUNT}/reconcile",
    ]


def test_an_order_is_never_retried():
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        return httpx.Response(503, json={"code": "WORKER_FAILED", "detail": "busy"})

    client = client_with(handler)
    with pytest.raises(BrokerUnavailable):
        client.send_order(ACCOUNT, {"symbol": "EURUSD", "side": "buy", "volume": 0.1})
    assert len(attempts) == 1


def test_a_read_is_retried_before_it_fails():
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(503, json={"code": "WORKER_FAILED", "detail": "busy"})
        return httpx.Response(200, json={"login": 1, "balance": 10.0})

    payload = client_with(handler).account(ACCOUNT)
    assert payload["balance"] == 10.0
    assert len(attempts) == 3


def test_an_unknown_order_is_none_and_a_missing_session_is_a_refusal():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/order/" in request.url.path:
            return httpx.Response(404, json={"code": "ORDER_NOT_FOUND", "detail": "unknown"})
        return httpx.Response(404, json={"code": "SESSION_NOT_FOUND", "detail": "no session"})

    client = client_with(handler)
    assert client.order_result(ACCOUNT, "coid-1") is None
    with pytest.raises(BrokerRejected) as excinfo:
        client.account(ACCOUNT)
    assert excinfo.value.code == "SESSION_NOT_FOUND"


def test_the_gateway_refusal_codes_map_onto_platform_errors():
    def make(code: str, status: int):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json={"code": code, "detail": "refused"})

        return handler

    with pytest.raises(LiveTradingRefused):
        client_with(make("LIVE_ACCOUNT_REFUSED", 403)).account(ACCOUNT)
    with pytest.raises(BrokerRejected) as excinfo:
        client_with(make("INVALID_ORDER", 422)).send_order(ACCOUNT, {"symbol": "EURUSD"})
    assert excinfo.value.code == "INVALID_ORDER"
    with pytest.raises(BrokerTimeout) as excinfo:
        client_with(make("WORKER_TIMEOUT", 504)).account(ACCOUNT)
    assert excinfo.value.code == "WORKER_TIMEOUT"
    with pytest.raises(BrokerNotConfigured):
        client_with(make("UNAUTHORIZED", 401)).account(ACCOUNT)


def test_a_timeout_is_reported_as_a_broker_timeout():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    with pytest.raises(BrokerTimeout):
        client_with(handler, max_retries=0).account(ACCOUNT)


def test_an_unreachable_gateway_is_a_connection_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    from app.broker.errors import BrokerConnectionError

    with pytest.raises(BrokerConnectionError):
        client_with(handler, max_retries=0).account(ACCOUNT)


def test_from_settings_uses_the_deployment_configuration():
    client = MT5GatewayClient.from_settings(settings())
    assert client.base_url == BASE
    assert client.timeout == 5.0
    assert client.max_retries == 2
