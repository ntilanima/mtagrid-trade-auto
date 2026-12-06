"""The read-only cTrader account transport and its monitor.

The WebSocket is scripted: these tests exercise the real frame encoding, the
authentication order, the account-only allow-list, ``moneyDigits`` scaling,
deposit-asset resolution, demo enforcement and credential redaction without
touching the network.  No order message can be produced by this module.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.broker.ctrader_account import (
    ACCOUNT_REQUEST_TYPES,
    CTraderAccountMonitor,
    CTraderAccountTransport,
    encode_account_request,
    is_live_host,
    mask_account_id,
    parse_trader,
)
from app.broker.ctrader_orders import CTRADER_EXECUTION_REQUEST_TYPES
from app.broker.ctrader_protocol import (
    PROTO_OA_ACCOUNT_AUTH_REQ,
    PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_APPLICATION_AUTH_REQ,
    PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_ASSET_LIST_REQ,
    PROTO_OA_ASSET_LIST_RES,
    PROTO_OA_TRADER_REQ,
    PROTO_OA_TRADER_RES,
    CTraderAPIError,
    CTraderNotAuthorised,
    CTraderProtocolError,
)
from app.config import Settings

ACCOUNT_ID = 1234567
SECRET = "super-secret-client-secret"
TOKEN = "super-secret-access-token"


def config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_client_id="client-id",
        ctrader_client_secret=SECRET,
        ctrader_access_token=TOKEN,
        ctrader_account_id=str(ACCOUNT_ID),
        ctrader_transport_enabled=True,
        ctrader_transport_kind="websocket",
        ctrader_host="demo.ctraderapi.com",
        ctrader_rate_limit_per_second=50,
        ctrader_timeout_seconds=4,
        ctrader_max_retries=0,
    )
    values.update(overrides)
    return Settings(**values)


def trader(
    *,
    balance: int = 1_234_567,
    money_digits: int | None = 2,
    deposit_asset_id: int | None = 1,
    leverage_cents: int | None = 10_000,
    is_live: bool = False,
    broker_name: str = "Acme FX",
) -> dict:
    payload = {
        "ctidTraderAccountId": ACCOUNT_ID,
        "balance": balance,
        "depositAssetId": deposit_asset_id,
        "leverageInCents": leverage_cents,
        "isLive": is_live,
        "brokerName": broker_name,
    }
    if money_digits is not None:
        payload["moneyDigits"] = money_digits
    return payload


ASSETS = [
    {"assetId": 1, "name": "USD", "displayName": "US Dollar", "digits": 2},
    {"assetId": 2, "name": "EUR", "displayName": "Euro", "digits": 2},
]


class FakeWebSocket:
    def __init__(self, server: "FakeServer") -> None:
        self.server = server
        self.buffer: list[str] = []
        self.closed = False

    def send(self, text: str) -> None:
        message = json.loads(text)
        for reply in self.server.respond(message):
            self.buffer.append(reply)

    def recv(self, timeout: float) -> str:
        assert timeout > 0
        if not self.buffer:
            raise TimeoutError("no reply")
        return self.buffer.pop(0)

    def close(self) -> None:
        self.closed = True


class FakeServer:
    def __init__(
        self,
        *,
        trader_row: dict | None = None,
        assets: list[dict] | None = None,
        error_type: int | None = None,
        error_code: str = "INVALID_REQUEST",
        silent: bool = False,
    ) -> None:
        self.trader_row = trader_row if trader_row is not None else trader()
        self.assets = ASSETS if assets is None else assets
        self.error_type = error_type
        self.error_code = error_code
        self.silent = silent
        self.requests: list[dict] = []
        self.connections: list[FakeWebSocket] = []

    def factory(self) -> FakeWebSocket:
        connection = FakeWebSocket(self)
        self.connections.append(connection)
        return connection

    def payload_types(self) -> list[int]:
        return [request["payloadType"] for request in self.requests]

    def respond(self, message: dict) -> list[str]:
        self.requests.append(message)
        payload_type = message["payloadType"]
        message_id = message.get("clientMsgId")
        if self.silent:
            return []
        if self.error_type == payload_type:
            return [
                _frame(
                    50,
                    {"errorCode": self.error_code, "description": "refused"},
                    message_id,
                )
            ]
        if payload_type == PROTO_OA_APPLICATION_AUTH_REQ:
            return [_frame(PROTO_OA_APPLICATION_AUTH_RES, {}, message_id)]
        if payload_type == PROTO_OA_ACCOUNT_AUTH_REQ:
            return [_frame(PROTO_OA_ACCOUNT_AUTH_RES, {"ctidTraderAccountId": ACCOUNT_ID}, message_id)]
        if payload_type == PROTO_OA_TRADER_REQ:
            return [_frame(PROTO_OA_TRADER_RES, {"trader": self.trader_row}, message_id)]
        if payload_type == PROTO_OA_ASSET_LIST_REQ:
            return [_frame(PROTO_OA_ASSET_LIST_RES, {"asset": self.assets}, message_id)]
        return []


def _frame(payload_type: int, payload: dict, message_id: str | None) -> str:
    return json.dumps(
        {"clientMsgId": message_id, "payloadType": payload_type, "payload": payload}
    )


def transport(server: FakeServer, **overrides) -> CTraderAccountTransport:
    return CTraderAccountTransport(
        config(**overrides), connection_factory=server.factory, sleep=lambda _: None
    )
def test_account_allow_list_is_account_only():
    assert ACCOUNT_REQUEST_TYPES == {2100, 2102, 2112, 2121}
    assert not (ACCOUNT_REQUEST_TYPES & CTRADER_EXECUTION_REQUEST_TYPES)
    for payload_type in (2106, 2108, 2109, 2110, 2111, 2143, 2144):
        with pytest.raises(CTraderProtocolError):
            encode_account_request(payload_type, {}, "m-1")


def test_the_account_transport_reads_trader_and_resolves_currency():
    server = FakeServer()
    connection = transport(server)
    snapshot = connection.fetch_account()

    assert server.payload_types() == [2100, 2102, 2121, 2112]
    assert snapshot["balance"] == pytest.approx(12_345.67)
    assert snapshot["currency"] == "USD"
    assert snapshot["leverage"] == pytest.approx(100.0)
    assert snapshot["broker"] == "Acme FX"
    assert snapshot["environment"] == "demo"
    assert snapshot["account"] == "****4567"
    assert snapshot["equity"] == pytest.approx(12_345.67)
    assert snapshot["used_margin"] is None
    assert snapshot["free_margin"] is None
    assert snapshot["authentication"] == {"application": True, "account": True}
    assert snapshot["money_digits"] == 2


def test_money_digits_are_never_assumed_to_be_two():
    server = FakeServer(trader_row=trader(balance=123_456_789, money_digits=4))
    snapshot = transport(server).fetch_account()
    assert snapshot["money_digits"] == 4
    assert snapshot["balance"] == pytest.approx(12_345.6789)


def test_a_missing_money_digits_leaves_the_balance_unavailable():
    server = FakeServer(trader_row=trader(money_digits=None))
    snapshot = transport(server).fetch_account()

    assert snapshot["balance"] is None
    assert "balance" in snapshot["unavailable_fields"]
    assert any("moneyDigits" in warning for warning in snapshot["warnings"])
    # The currency is still resolvable and is not replaced by USD by default.
    assert snapshot["currency"] == "USD"


def test_the_deposit_currency_comes_from_the_asset_list_not_configuration():
    server = FakeServer(
        trader_row=trader(deposit_asset_id=2), assets=ASSETS
    )
    snapshot = transport(server).fetch_account()
    assert snapshot["currency"] == "EUR"


def test_an_unresolved_deposit_asset_leaves_the_currency_unavailable():
    server = FakeServer(trader_row=trader(deposit_asset_id=99))
    snapshot = transport(server).fetch_account()
    assert snapshot["currency"] is None
    assert "currency" in snapshot["unavailable_fields"]


def test_a_live_trader_payload_is_refused():
    with pytest.raises(CTraderNotAuthorised):
        parse_trader(
            {"trader": trader(is_live=True)}, {}, expected_account_id=ACCOUNT_ID
        )


def test_a_live_host_under_a_demo_declaration_is_refused_by_validation():
    assert is_live_host("live.ctraderapi.com") is True
    assert is_live_host("demo.ctraderapi.com") is False
    assert is_live_host("") is True
    # AM-1 §1.5: the host and the declaration must agree, so the refusal now
    # happens at Settings before any transport is constructed.
    with pytest.raises(ValidationError):
        config(ctrader_host="live.ctraderapi.com")


def test_a_demo_declaration_on_a_live_host_is_refused_by_the_transport_too():
    """Defence in depth: a forged config cannot open the session either."""

    forged = config().model_copy(update={"ctrader_host": "live.ctraderapi.com"})
    with pytest.raises(CTraderNotAuthorised):
        CTraderAccountTransport(forged)


def test_a_live_declaration_without_the_conjunction_is_refused():
    # The conjunction is enforced at Settings...
    with pytest.raises(ValidationError):
        config(ctrader_is_demo=False)
    # ...and again at the transport, so a forged config is not a way in.
    forged = config().model_copy(update={"ctrader_is_demo": False})
    with pytest.raises(CTraderNotAuthorised):
        CTraderAccountTransport(forged)


def test_an_order_message_never_leaves_the_account_session():
    server = FakeServer()
    connection = transport(server)
    with pytest.raises(CTraderProtocolError):
        connection.request(2106, {"symbolId": 1}, 2126)
    assert server.requests == []


def test_authentication_errors_never_contain_credentials():
    server = FakeServer(error_type=PROTO_OA_APPLICATION_AUTH_REQ)
    connection = transport(server)
    with pytest.raises(CTraderAPIError) as error:
        connection.fetch_account()

    text = str(error.value)
    assert SECRET not in text
    assert TOKEN not in text
    assert error.value.code == "INVALID_REQUEST"


def test_mask_account_id_keeps_only_the_last_four_digits():
    assert mask_account_id(ACCOUNT_ID) == "****4567"
    assert mask_account_id("") == ""
def parsed_snapshot() -> dict:
    return parse_trader(
        {"trader": trader()},
        {1: {"assetId": 1, "name": "USD", "displayName": "US Dollar"}},
        expected_account_id=ACCOUNT_ID,
    )


class StubTransport:
    def __init__(self, *, result: dict | None = None, error: Exception | None = None) -> None:
        self.result = result or parsed_snapshot()
        self.error = error
        self.calls = 0
        self.closed = False

    def fetch_account(self) -> dict:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return dict(self.result)

    def close(self) -> None:
        self.closed = True


def monitor_with(*transports: StubTransport, **overrides) -> CTraderAccountMonitor:
    queue = list(transports)

    def factory(_cfg):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return CTraderAccountMonitor(
        config(**overrides),
        transport_factory=factory,
        clock=lambda: 1.0,
        now=lambda: "2026-12-03T00:00:00+00:00",
    )


def test_configuration_alone_never_looks_connected():
    monitor = monitor_with(StubTransport())
    snapshot = monitor.snapshot()

    assert snapshot["connected"] is False
    assert snapshot["verified"] is False
    assert snapshot["last_sync"] is None
    assert snapshot["balance"] is None
    assert snapshot["configuration"]["api_approved"] is True


def test_a_disabled_transport_is_refused_without_opening_a_socket():
    gate_transport = StubTransport()
    monitor = monitor_with(gate_transport, ctrader_transport_enabled=False)
    snapshot = monitor.refresh()

    assert snapshot["available"] is False
    assert snapshot["connected"] is False
    assert snapshot["error"]["code"] == "TRANSPORT_DISABLED"
    assert gate_transport.calls == 0


def test_missing_approval_is_refused():
    gate_transport = StubTransport()
    monitor = monitor_with(gate_transport, ctrader_api_approved=False)
    snapshot = monitor.refresh()

    assert snapshot["error"]["code"] == "API_NOT_APPROVED"
    assert gate_transport.calls == 0


def test_a_successful_read_marks_the_account_verified():
    stub = StubTransport()
    monitor = monitor_with(stub)
    snapshot = monitor.refresh()

    assert snapshot["connected"] is True
    assert snapshot["verified"] is True
    assert snapshot["available"] is True
    assert snapshot["last_sync"] == "2026-12-03T00:00:00+00:00"
    assert snapshot["balance"] == pytest.approx(12_345.67)
    assert snapshot["currency"] == "USD"
    assert snapshot["equity"] == pytest.approx(12_345.67)
    assert stub.closed is True

    text = json.dumps(snapshot)
    assert SECRET not in text
    assert TOKEN not in text
    assert str(ACCOUNT_ID) not in text


def test_a_later_failure_keeps_the_last_values_but_disconnects():
    good = StubTransport()
    bad = StubTransport(
        error=RuntimeError(
            f"proxy refused token {TOKEN} client {SECRET} account {ACCOUNT_ID} 987654321"
        )
    )
    monitor = monitor_with(good, bad)
    monitor.refresh()
    snapshot = monitor.refresh()

    assert snapshot["connected"] is False
    assert snapshot["verified"] is False
    assert snapshot["stale"] is True
    assert snapshot["balance"] == pytest.approx(12_345.67)  # last good value
    assert snapshot["error"]["code"] == "RuntimeError"
    for secret in (TOKEN, SECRET, str(ACCOUNT_ID), "987654321"):
        assert secret not in snapshot["error"]["message"]


def test_the_snapshot_is_a_copy_not_a_shared_mutable():
    monitor = monitor_with(StubTransport())
    first = monitor.snapshot()
    first["balance"] = 999.0
    assert monitor.snapshot()["balance"] is None
