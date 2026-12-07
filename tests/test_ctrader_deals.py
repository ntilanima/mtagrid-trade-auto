"""``ProtoOADealListReq`` — cTrader's realised deal history.

Realised money is only available from the broker's own deal records, so this
message is what makes ``commission``/``swap``/``profit`` real for cTrader
instead of ``—``. The rules under test are the protocol's own: money is an int64
scaled by ``moneyDigits``, volume is in lot-size cents (never lots), and the
window is bounded by the API.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.broker.ctrader_execution import (
    CTraderExecutionAdapter,
    SimulatedCTraderExecutionBackend,
)
from app.broker.ctrader_execution_transport import (
    ALLOWED_SESSION_TYPES,
    encode_execution_frame,
)
from app.broker.ctrader_orders import (
    CTRADER_EXECUTION_REQUEST_TYPES,
    CTRADER_READ_REQUEST_TYPES,
    DEAL_LIST_MAX_PERIOD_DAYS,
    DEAL_LIST_REQ,
    decode_deal_list_response,
    encode_deal_list_request,
)
from app.broker.errors import BrokerRejected
from app.broker.models import OrderSide
from app.config import Settings
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.engine import ExecutionEngine
from app.execution.state import DatabaseExecutionStore
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2025, 6, 2, 10, tzinfo=timezone.utc)


def make_config(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        account_balance=10_000,
        risk_per_trade_pct=0.5,
        daily_loss_limit_pct=1.0,
        max_daily_trades=10,
        max_open_positions=3,
        max_open_risk_pct=2.0,
        min_reward_risk=1.5,
        max_spread_pips=2.0,
        execution_layer_enabled=True,
        execution_environment="demo",
        broker_routing="ctrader_only",
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_is_demo=True,
        ctrader_execution_simulated=True,
        # A simulated fill still belongs to an account: name it, never invent it.
        ctrader_account_id="99000123",
    )
    values.update(overrides)
    return Settings(**values)


def signal() -> TradeSignal:
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=BAR_TIME,
        entry_price=1.1,
        stop_price=1.0955,
        target_price=1.109,
        atr=0.003,
        rsi=55.0,
        adx=28.0,
        reasons=("deals-test",),
    )


class CapturingBackend(SimulatedCTraderExecutionBackend):
    """The simulated session, remembering every deal request it receives."""

    def __init__(self, config: Settings) -> None:
        super().__init__(config)
        self.deal_requests: list[dict] = []

    def deal_list(self, payload):  # noqa: ANN001 - test double
        self.deal_requests.append(dict(payload.get("payload", payload)))
        return super().deal_list(payload)


def connected_adapter(config: Settings | None = None, backend=None):
    config = config or make_config()
    backend = backend or SimulatedCTraderExecutionBackend(config)
    backend.connected = True
    adapter = CTraderExecutionAdapter(config, backend=backend)
    adapter.connect()
    return adapter, backend


def open_and_close(adapter) -> str:
    """Open a 0.1-lot long through the adapter, then close it fully."""

    position = adapter.positions()[0] if adapter.positions() else None
    assert position is None
    from app.broker.models import OrderRequest, OrderType

    spec = adapter.instrument("EURUSD")
    quote = adapter.quote("EURUSD")
    request = OrderRequest(
        client_order_id="sg-deal-test",
        signal_id="sig-deal-test",
        symbol="EURUSD",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        volume=0.1,
        stop_price=round(quote.bid - 0.0045, 5),
        target_price=round(quote.bid + 0.0090, 5),
        reference_price=quote.ask,
    )
    adapter.submit_market_order(request)
    position_id = adapter.positions()[0].position_id
    adapter.close_position(position_id)
    return position_id


# --- the request --------------------------------------------------------
def test_the_deal_request_encodes_the_documented_payload() -> None:
    payload = encode_deal_list_request(
        account_id=42,
        from_timestamp_ms=1_764_000_000_000,
        to_timestamp_ms=1_764_600_000_000,
        position_id=99,
        max_rows=50,
    )
    assert payload == {
        "ctidTraderAccountId": 42,
        "fromTimestamp": 1_764_000_000_000,
        "toTimestamp": 1_764_600_000_000,
        "positionId": 99,
        "maxRows": 50,
    }

    minimal = encode_deal_list_request(
        account_id=42, from_timestamp_ms=1, to_timestamp_ms=2
    )
    assert "positionId" not in minimal and "maxRows" not in minimal


def test_the_deal_request_refuses_an_impossible_window() -> None:
    from app.broker.ctrader_protocol import CTraderProtocolError

    with pytest.raises(CTraderProtocolError):
        encode_deal_list_request(account_id=1, from_timestamp_ms=2, to_timestamp_ms=1)

    too_wide = (DEAL_LIST_MAX_PERIOD_DAYS + 1) * 86_400_000
    with pytest.raises(CTraderProtocolError):
        encode_deal_list_request(
            account_id=1, from_timestamp_ms=0, to_timestamp_ms=too_wide
        )


# --- the response -------------------------------------------------------
def test_the_deal_response_scales_money_and_volume() -> None:
    payload = {
        "moneyDigits": 2,
        "deal": [
            {
                "dealId": 7,
                "orderId": 8,
                "positionId": 99,
                "symbolId": 4,
                "tradeSide": 2,
                "volume": 1_000_000,
                "filledVolume": 1_000_000,
                "executionPrice": 1.1042,
                "profit": 1250,
                "commission": -70,
                "swap": -20,
                "executionTimestamp": 1_764_000_000_000,
                "comment": "closed",
            }
        ],
    }
    rows = decode_deal_list_response(payload, lot_size_for=lambda sid: 10_000_000)

    assert len(rows) == 1
    row = rows[0]
    assert row["position_id"] == "99"
    assert row["symbol_id"] == 4
    assert row["side"] == "sell"
    assert row["volume"] == pytest.approx(0.1)  # cents → lots, not lots × 100
    assert row["price"] == pytest.approx(1.1042)
    assert row["profit"] == pytest.approx(12.5)
    assert row["commission"] == pytest.approx(-0.70)
    assert row["swap"] == pytest.approx(-0.20)
    assert row["fee"] is None  # cTrader folds fees into commission
    assert row["time"] == pytest.approx(1_764_000_000.0)  # ms → seconds


def test_a_deal_without_a_scale_reports_unknown_money() -> None:
    payload = {
        "deal": [
            {
                "positionId": 1,
                "symbolId": 4,
                "volume": 1_000_000,
                "executionPrice": 1.1,
                "profit": 1250,
                "commission": -70,
                "swap": -20,
            }
        ]
    }
    row = decode_deal_list_response(payload)[0]
    assert row["profit"] is None
    assert row["commission"] is None
    assert row["swap"] is None


def test_a_deal_without_volume_or_price_is_skipped() -> None:
    payload = {
        "deal": [
            {"positionId": 1, "symbolId": 4, "volume": 0, "executionPrice": 1.1},
            {"positionId": 2, "symbolId": 4, "volume": 1_000_000, "executionPrice": 0},
            {"positionId": 3, "symbolId": 4, "volume": 1_000_000, "executionPrice": 1.1},
        ]
    }
    rows = decode_deal_list_response(payload)
    assert [row["position_id"] for row in rows] == ["3"]


def test_a_closing_deal_reads_its_money_from_the_close_detail() -> None:
    """The shape captured from the live EGM demo account on 2026-12-04.

    cTrader puts the realised money in ``closePositionDetail``: ``grossProfit``
    -180, ``swap`` 0 and ``commission`` -54 (the *round trip*), all scaled by the
    nested ``moneyDigits``. The deal-level ``commission`` (-27) is only the
    closing leg, so using both would double count.
    """

    payload = {
        "deal": [
            {
                "dealId": 49_891_826,
                "orderId": 53_796_018,
                "positionId": 44_763_055,
                "volume": 900_000,
                "filledVolume": 900_000,
                "symbolId": 1,
                "createTimestamp": 1_796_312_774_580,
                "executionTimestamp": 1_796_312_774_859,
                "executionPrice": 1.08215,
                "tradeSide": 1,
                "dealStatus": 2,
                "commission": -27,
                "closePositionDetail": {
                    "entryPrice": 1.08195,
                    "grossProfit": -180,
                    "swap": 0,
                    "commission": -54,
                    "balance": 99_706,
                    "closedVolume": 900_000,
                    "moneyDigits": 2,
                },
            }
        ],
        "moneyDigits": 2,
        "hasMore": False,
    }

    row = decode_deal_list_response(
        payload, lot_size_for=lambda sid: 10_000_000
    )[0]

    assert row["closed"] is True
    assert row["position_id"] == "44763055"
    assert row["side"] == "buy"
    assert row["volume"] == pytest.approx(0.09)
    assert row["price"] == pytest.approx(1.08215)
    assert row["profit"] == pytest.approx(-1.80)  # grossProfit -180 / 10^2
    assert row["swap"] == pytest.approx(0.0)
    assert row["commission"] == pytest.approx(-0.54)  # round trip, not -0.81
    assert row["entry_price"] == pytest.approx(1.08195)


def test_an_entry_deal_carries_no_realised_profit() -> None:
    """The opening leg is commission-only; it must not claim a profit."""

    payload = {
        "moneyDigits": 2,
        "deal": [
            {
                "positionId": 7,
                "symbolId": 1,
                "volume": 1_000_000,
                "executionPrice": 1.1,
                "tradeSide": 2,
                "commission": -30,
                "executionTimestamp": 1_796_312_000_000,
            }
        ],
    }
    row = decode_deal_list_response(payload, lot_size_for=lambda sid: 10_000_000)[0]
    assert row["closed"] is False
    assert row["profit"] is None
    assert row["swap"] is None
    assert row["commission"] == pytest.approx(-0.30)


def test_the_engine_does_not_double_count_the_round_trip(clean_db) -> None:
    from types import SimpleNamespace

    from app.broker.models import TradeRecord
    from app.execution.state import DatabaseExecutionStore

    class FakeAdapter:
        name = "ctrader"

        def trade_history(self, days: int = 7):
            return [
                TradeRecord(
                    broker="ctrader",
                    position_id="7",
                    symbol="EURUSD",
                    side=OrderSide.SELL,
                    volume=0.09,
                    price=1.08195,
                    commission=-0.27,
                    closed=False,
                ),
                TradeRecord(
                    broker="ctrader",
                    position_id="7",
                    symbol="EURUSD",
                    side=OrderSide.BUY,
                    volume=0.09,
                    price=1.08215,
                    profit=-1.80,
                    commission=-0.54,
                    swap=0.0,
                    closed=True,
                ),
            ]

    engine = ExecutionEngine(
        {"ctrader": SimpleNamespace(name="ctrader")},
        store=DatabaseExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(make_config()),
        config=make_config(),
    )

    costs = engine._realised_costs(FakeAdapter(), "7")

    assert costs["profit"] == pytest.approx(-1.80)
    assert costs["commission"] == pytest.approx(-0.54)  # not -0.81
    assert costs["swap"] == pytest.approx(0.0)


def test_the_engine_falls_back_to_every_leg_when_none_is_marked_closed(
    clean_db,
) -> None:
    from types import SimpleNamespace

    from app.broker.models import TradeRecord
    from app.execution.state import DatabaseExecutionStore

    class OldDeals:
        name = "mt5"

        def trade_history(self, days: int = 7):
            return [
                TradeRecord(
                    broker="mt5",
                    position_id="9",
                    symbol="EURUSD",
                    side=OrderSide.BUY,
                    volume=0.1,
                    price=1.1,
                    profit=5.0,
                    commission=-0.5,
                )
            ]

    engine = ExecutionEngine(
        {"mt5": SimpleNamespace(name="mt5")},
        store=DatabaseExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(make_config()),
        config=make_config(),
    )

    costs = engine._realised_costs(OldDeals(), "9")
    assert costs["profit"] == pytest.approx(5.0)
    assert costs["commission"] == pytest.approx(-0.5)


def test_the_orders_session_allows_the_deal_request_only() -> None:
    frame = encode_execution_frame(DEAL_LIST_REQ, {"ctidTraderAccountId": 1}, "m-1")
    assert '"payloadType":2133' in frame

    assert DEAL_LIST_REQ in ALLOWED_SESSION_TYPES
    # Read-only: it must not invalidate the position snapshot like an order does.
    assert DEAL_LIST_REQ not in CTRADER_EXECUTION_REQUEST_TYPES
    assert CTRADER_READ_REQUEST_TYPES == frozenset({DEAL_LIST_REQ})

    with pytest.raises(BrokerRejected) as error:
        encode_execution_frame(9_999, {}, "m-2")
    assert error.value.code == "PAYLOAD_TYPE_NOT_ALLOWED"



# --- the adapter --------------------------------------------------------
def test_the_adapter_maps_deals_to_trade_records() -> None:
    adapter, _backend = connected_adapter()
    position_id = open_and_close(adapter)

    records = adapter.trade_history(days=1)

    assert len(records) == 1
    record = records[0]
    assert record.broker == "ctrader"
    assert record.position_id == position_id
    assert record.symbol == "EURUSD"  # resolved from symbolId, not guessed
    assert record.side is OrderSide.SELL  # the closing deal is opposite
    assert record.volume == pytest.approx(0.1)
    assert record.commission is not None and record.commission < 0
    assert record.swap is not None
    assert record.profit is not None
    assert record.net is not None


def test_the_adapter_clamps_the_window_to_what_ctrader_answers() -> None:
    config = make_config()
    backend = CapturingBackend(config)
    adapter, _ = connected_adapter(config, backend)

    adapter.trade_history(days=30)

    assert backend.deal_requests, "the adapter must ask for deals"
    request = backend.deal_requests[0]
    span_ms = request["toTimestamp"] - request["fromTimestamp"]
    assert span_ms <= DEAL_LIST_MAX_PERIOD_DAYS * 86_400_000
    assert request["ctidTraderAccountId"] == adapter._account_id


def test_a_backend_without_deal_support_reports_nothing() -> None:
    class NoDeals(SimulatedCTraderExecutionBackend):
        deal_list = None  # type: ignore[assignment]

    adapter, _ = connected_adapter(make_config(), NoDeals(make_config()))
    assert adapter.trade_history() == []


def test_a_deal_for_an_unknown_symbol_is_not_guessed() -> None:
    class ForeignSymbol(SimulatedCTraderExecutionBackend):
        def deal_list(self, payload):  # noqa: ANN001 - test double
            return {
                "deal": [
                    {
                        "positionId": 1,
                        "symbolId": 9_999,
                        "volume": 1_000_000,
                        "executionPrice": 1.1,
                        "moneyDigits": 2,
                        "profit": 100,
                        "executionTimestamp": 1_764_000_000_000,
                    }
                ]
            }

    adapter, _ = connected_adapter(make_config(), ForeignSymbol(make_config()))
    assert adapter.trade_history() == []


def test_trade_history_needs_a_connection() -> None:
    from app.broker.errors import BrokerConnectionError

    config = make_config()
    backend = SimulatedCTraderExecutionBackend(config)
    backend.connected = True
    adapter = CTraderExecutionAdapter(config, backend=backend)
    # Never connected: the adapter holds no account, so asking the broker for
    # deals would be a request on a session that does not exist.
    with pytest.raises(BrokerConnectionError):
        adapter.trade_history()


# --- the engine persists what the broker reported -----------------------
def test_a_ctrader_close_persists_the_realised_costs(clean_db) -> None:
    config = make_config()
    backend = SimulatedCTraderExecutionBackend(config)
    backend.connected = True
    adapter = CTraderExecutionAdapter(config, backend=backend)
    adapter.connect()
    engine = ExecutionEngine(
        {"ctrader": adapter},
        store=DatabaseExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
    )

    report = engine.submit(signal())
    assert report.accepted is True
    result = report.results[0]

    engine.close_position("ctrader", result.broker_order_id)

    entry = engine.store.get("ctrader", result.client_order_id)
    assert entry.status == "closed"
    assert entry.commission is not None and entry.commission < 0
    assert entry.profit is not None
    assert entry.swap is not None

    closure = engine.events.for_order("ctrader", result.client_order_id)[-1]
    assert closure.stage == "closure"
    assert closure.detail["commission"] == pytest.approx(entry.commission)

