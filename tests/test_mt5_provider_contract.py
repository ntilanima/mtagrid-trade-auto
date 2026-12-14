"""P1/R12/R11: the application, unchanged, against a live provider bridge.

This is the contract harness the plan promised. It starts the provider bridge on a
real loopback socket and drives it with the **application's own** client and
adapter — ``app/broker/mt5_gateway.MT5GatewayClient`` and
``app/broker/mt5_account.MT5AccountAdapter`` — plus the operator verifier
``scripts/verify_mt5_gateway.py``. If these pass, switching transport is a change
of ``MT5_BRIDGE_URL`` and nothing else.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
for entry in (ROOT / "bridge", ROOT / "scripts"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from mt5_provider.app import create_app  # noqa: E402
from mt5_provider.settings import ProviderSettings  # noqa: E402
from verify_mt5_gateway import probe  # noqa: E402

from app.broker.models import OrderRequest, OrderSide, OrderType  # noqa: E402
from app.broker.mt5_account import MT5AccountAdapter  # noqa: E402
from app.broker.mt5_gateway import MT5GatewayClient  # noqa: E402
from app.config import Settings  # noqa: E402

TOKEN = "c" * 32
ACCOUNT = "11111111-2222-3333-4444-555555555555"
CREDS = {
    "login": "1234567",
    "password": "demo-password-value",
    "server": "EGM Securities-Demo",
}


def _account(**overrides) -> dict:
    values = {
        "id": ACCOUNT,
        "name": "Provider demo",
        "broker": "mt5",
        "environment": "demo",
        "execution_mode": "demo",
        "symbols": ["EURUSD"],
        "timeframes": ["H1"],
        "live_trading_authorised": False,
        "credentials": {"present": True},
    }
    values.update(overrides)
    return values


def _settings(**overrides) -> ProviderSettings:
    values = dict(
        _env_file=None,
        mt5_provider_token=TOKEN,
        mt5_provider_symbols="EURUSD,GBPUSD",
        mt5_provider_allowed_servers="EGM Securities-Demo",
        mt5_provider_environment="demo",
        mt5_provider_max_sessions=2,
    )
    values.update(overrides)
    return ProviderSettings(**values)


def _serve(app) -> tuple[uvicorn.Server, int]:
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="error", lifespan="off"
    )
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started, "the provider bridge did not start"
    return server, server.servers[0].sockets[0].getsockname()[1]


@pytest.fixture()
def bridge():
    server, port = _serve(create_app(_settings()))
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True


@pytest.fixture()
def client(bridge) -> MT5GatewayClient:
    return MT5GatewayClient(bridge, TOKEN)


@pytest.fixture()
def adapter(client, bridge) -> MT5AccountAdapter:
    config = Settings(
        _env_file=None,
        mt5_bridge_url=bridge,
        mt5_bridge_token=TOKEN,
        mt5_symbol_suffix="",
        min_lot_size=0.01,
        lot_step=0.01,
        max_lot_size=5.0,
    )
    return MT5AccountAdapter(_account(), CREDS, config=config, client=client)


def _open(adapter: MT5AccountAdapter):
    info = adapter.connect()
    assert info.is_demo is True
    return info


def test_the_application_connects_and_reads_the_account(adapter):
    info = _open(adapter)

    assert info.broker == "mt5"
    assert info.account_id == "1234567"
    assert info.currency == "USD"
    assert info.balance == 10_000.0
    assert info.equity == 10_000.0
    assert info.environment.value == "demo"
    assert info.server == "EGM Securities-Demo"


def test_the_application_reads_specifications_the_way_it_expects(adapter):
    _open(adapter)
    spec = adapter.instrument("EURUSD")

    assert spec.broker_symbol == "EURUSD"
    assert spec.digits == 5
    assert spec.volume_min == 0.01
    assert spec.volume_step == 0.01
    assert spec.contract_size == 100_000.0
    assert spec.min_stop_distance == pytest.approx(10 * 0.00001)


def test_the_application_reads_quotes_and_candles(adapter):
    _open(adapter)

    quote = adapter.quote("EURUSD")
    assert quote.bid > 0 and quote.ask > quote.bid

    bars = adapter.candles("EURUSD", "H1", 10)
    assert len(bars) == 10
    assert {"timestamp", "open", "high", "low", "close"} <= set(bars[0])


def test_the_application_submits_an_order_and_reads_it_back(adapter):
    _open(adapter)
    quote = adapter.quote("EURUSD")
    request = OrderRequest(
        client_order_id="contract-order-1",
        signal_id="signal-1",
        symbol="EURUSD",
        side=OrderSide.BUY,
        volume=0.1,
        stop_price=float(quote.bid) - 0.0020,
        target_price=float(quote.ask) + 0.0040,
        reference_price=float(quote.ask),
    )

    result = adapter.submit_order(request)

    assert result.accepted is True
    assert result.broker_order_id
    positions = adapter.positions()
    assert len(positions) == 1
    assert positions[0].symbol == "EURUSD"
    assert positions[0].stop_price == pytest.approx(float(quote.bid) - 0.0020)
    assert adapter.order_result("contract-order-1") is not None
    # Idempotency survives the HTTP boundary: the same key returns the same order.
    again = adapter.submit_order(request)
    assert again.broker_order_id == result.broker_order_id
    assert len(adapter.positions()) == 1


def test_the_application_modifies_and_closes_a_position(adapter):
    _open(adapter)
    quote = adapter.quote("EURUSD")
    adapter.submit_order(
        OrderRequest(
            client_order_id="contract-order-2",
            signal_id="signal-2",
            symbol="EURUSD",
            side=OrderSide.BUY,
            volume=0.1,
            stop_price=float(quote.bid) - 0.0020,
            reference_price=float(quote.ask),
        )
    )
    position = adapter.positions()[0]

    modified = adapter.modify_position(position.position_id, stop_price=1.0500)
    assert modified.accepted is True
    assert adapter.positions()[0].stop_price == pytest.approx(1.0500)

    closed = adapter.close_position(position.position_id)
    assert closed.accepted is True
    assert adapter.positions() == []


def test_the_application_places_and_cancels_a_pending_order(adapter):
    _open(adapter)
    quote = adapter.quote("EURUSD")
    price = float(quote.ask) + 0.0050

    placed = adapter.submit_order(
        OrderRequest(
            client_order_id="contract-pending-1",
            signal_id="signal-pending-1",
            symbol="EURUSD",
            side=OrderSide.BUY,
            volume=0.1,
            stop_price=price - 0.0020,
            order_type=OrderType.STOP,
            price=price,
        )
    )
    assert placed.accepted is True

    pending = adapter.pending_orders()
    assert len(pending) == 1
    assert pending[0].order_type is OrderType.STOP

    cancelled = adapter.cancel_order(pending[0].order_id)
    assert cancelled.accepted is True
    assert adapter.pending_orders() == []


def test_the_application_reads_history_with_honest_nulls(adapter):
    _open(adapter)
    quote = adapter.quote("EURUSD")
    adapter.submit_order(
        OrderRequest(
            client_order_id="contract-history-1",
            signal_id="signal-history-1",
            symbol="EURUSD",
            side=OrderSide.BUY,
            volume=0.1,
            stop_price=float(quote.bid) - 0.0020,
            reference_price=float(quote.ask),
        )
    )
    adapter.close_position(adapter.positions()[0].position_id)

    records = adapter.trade_history(days=7)

    assert records
    assert records[-1].closed is True
    assert records[-1].commission is None


def test_the_operator_verifier_is_ready_against_the_provider(bridge):
    report = probe(bridge, TOKEN, require_terminal=True)

    assert report["ok"] is True, report
    assert report["health"]["transport"] == "provider"
    assert report["health"]["simulated"] is True
    terminal = next(row for row in report["checks"] if row["check"] == "terminal")
    assert "SIMULATED" in terminal["detail"]
