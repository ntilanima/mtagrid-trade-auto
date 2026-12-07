"""Notification wiring: engines and orders announce, and delivery never matters.

Every assertion here is about the *event* and its payload, not about Telegram.
Delivery is optional by design: the tests inject a fake sender, and a disabled
notifier must simply count nothing as sent.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

import pytest

from app.accounts import AccountService
from app.broker.base import BrokerAdapter
from app.broker.errors import BrokerRejected
from app.broker.models import (
    AccountInfo,
    Environment,
    InstrumentSpec,
    OrderRequest,
    OrderResult,
    OrderStatus,
    Quote,
)
from app.config import Settings
from app.engines.service import EngineService
from app.engines.state import EngineState
from app.engines.supervisor import EngineSupervisor
from app.execution.account_engine import AccountExecutionEngine
from app.execution.control import InMemoryExecutionControl
from app.execution.state import InMemoryExecutionStore
from app.observability import notifications
from app.observability.notifications import Notifier
from app.risk.gate import RiskContext
from app.strategies.base import TradeSignal

ACCOUNT = "8f14e45f-ceea-467a-9a2f-1b1c2d3e4f50"


class Collected:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def __call__(self, event: str, message: str, **fields) -> None:
        self.events.append((event, message, fields))

    def codes(self) -> list[str]:
        return [event for event, _message, _fields in self.events]


@pytest.fixture()
def collected(monkeypatch):
    sink = Collected()
    monkeypatch.setattr(notifications, "notify_async", sink)
    return sink


# --- engine lifecycle -----------------------------------------------------


class Worker:
    def __init__(self, engine, account, service) -> None:
        self.engine = engine
        self.account = account
        self.service = service
        self.fail_startup = False
        self.policy_stop = None

    def startup(self):
        if self.fail_startup:
            raise RuntimeError("gateway down")
        return {"started": True}

    def tick(self):
        self.service.heartbeat(self.engine["engine_id"], tick=True)
        return {"policy_stop": self.policy_stop}

    def shutdown(self):
        return None


class Threads:
    def __init__(self, target=None, args=(), name=None, daemon=None) -> None:
        self._alive = False

    def start(self) -> None:
        self._alive = True

    def is_alive(self) -> bool:
        return self._alive

    def join(self, timeout=None) -> None:
        self._alive = False


def _engine(name="Notify account") -> dict:
    accounts = AccountService()
    account = accounts.create_account(
        {
            "name": name,
            "broker": "ctrader",
            "environment": "demo",
            "execution_mode": "paper",
        }
    )
    return accounts.register_engine(account["id"])


def _supervisor(workers: list[Worker]) -> EngineSupervisor:
    def factory(engine, account, service):
        worker = Worker(engine, account, service)
        workers.append(worker)
        return worker

    return EngineSupervisor(
        EngineService(owner="notify-test:1"),
        worker_factory=factory,
        tick_interval_seconds=3600,
        thread_factory=Threads,
    )


def test_start_and_stop_are_announced(clean_db, collected):
    engine = _engine()
    supervisor = _supervisor([])

    supervisor.start_engine(engine["engine_id"])
    supervisor.stop_engine(engine["engine_id"], reason="operator")

    #: Scoped to the engine's own events. Registration now announces itself too
    #: (`account_registered`), and a test that pinned the whole stream would fail
    #: every time a new event is added rather than when this behaviour breaks.
    assert [code for code in collected.codes() if code.startswith("engine_")] == [
        "engine_started",
        "engine_stopped",
    ]
    started = next(event for event in collected.events if event[0] == "engine_started")
    stopped = next(event for event in collected.events if event[0] == "engine_stopped")
    assert started[2]["account"] == "Notify account"
    assert "Positions are untouched" in stopped[1]


def test_a_pause_is_announced(clean_db, collected):
    engine = _engine()
    supervisor = _supervisor([])
    supervisor.start_engine(engine["engine_id"])

    supervisor.pause_engine(engine["engine_id"], reason="operator")

    assert collected.codes()[-1] == "engine_paused"
    assert "operator" in collected.events[-1][1]


def test_a_policy_pause_is_announced_with_its_code(clean_db, collected):
    engine = _engine()
    workers: list[Worker] = []
    supervisor = _supervisor(workers)
    supervisor.start_engine(engine["engine_id"])
    workers[0].policy_stop = {"code": "DAILY_LOSS_LIMIT", "message": "lost 120"}

    supervisor.run_once(engine["engine_id"])

    event, message, fields = collected.events[-1]
    assert event == "engine_policy_pause"
    assert fields["code"] == "DAILY_LOSS_LIMIT"
    assert "lost 120" in message
    assert EngineService().get(engine["engine_id"])["state"] == EngineState.PAUSED


def test_a_failed_start_is_announced_as_an_error(clean_db, collected):
    engine = _engine()
    workers: list[Worker] = []
    supervisor = _supervisor(workers)

    def factory(engine_row, account, service):
        worker = Worker(engine_row, account, service)
        worker.fail_startup = True
        workers.append(worker)
        return worker

    supervisor._factory = factory  # noqa: SLF001 - exercises the real path
    with pytest.raises(Exception):
        supervisor.start_engine(engine["engine_id"])

    assert [code for code in collected.codes() if code.startswith("engine_")] == ["engine_error"]
    error = next(event for event in collected.events if event[0] == "engine_error")
    assert "gateway down" in error[1]



# --- order outcomes -------------------------------------------------------


def settings(**overrides) -> Settings:
    values = dict(_env_file=None, max_spread_pips=2.0, min_reward_risk=1.5)
    values.update(overrides)
    return Settings(**values)


def signal() -> TradeSignal:
    return TradeSignal(
        strategy="fake",
        symbol="EURUSD",
        timeframe="H1",
        direction="BUY",
        bar_time=datetime(2026, 1, 5, 10, tzinfo=timezone.utc),
        entry_price=1.1,
        stop_price=1.095,
        target_price=1.11,
        atr=0.0012,
        rsi=57.0,
        adx=28.0,
    )


def context(**overrides) -> RiskContext:
    values = dict(
        equity=10_000.0,
        starting_balance=10_000.0,
        open_positions=0,
        open_risk_amount=0.0,
        day_realized_pnl=0.0,
        trades_today=0,
        symbol_has_open_position=False,
        spread_pips=0.8,
        peak_equity=10_000.0,
        week_realized_pnl=0.0,
        month_realized_pnl=0.0,
        consecutive_losses=0,
        open_symbols=(),
    )
    values.update(overrides)
    return RiskContext(**values)


class FakeAdapter(BrokerAdapter):
    name = "mt5"

    def __init__(self, *, fail: Exception | None = None) -> None:
        self.submitted: list[OrderRequest] = []
        self.fail = fail

    @property
    def environment(self) -> Environment:
        return Environment.DEMO

    @property
    def is_connected(self) -> bool:
        return True

    def connect(self) -> AccountInfo:
        return self.account_info()

    def disconnect(self) -> None:
        return None

    def account_info(self) -> AccountInfo:
        return AccountInfo(
            broker="mt5",
            account_id="1234567",
            currency="USD",
            balance=10_000.0,
            equity=10_000.0,
            environment=Environment.DEMO,
            is_demo=True,
        )

    def instruments(self) -> dict[str, InstrumentSpec]:
        return {
            "EURUSD": InstrumentSpec(
                broker="mt5",
                symbol="EURUSD",
                broker_symbol="EURUSD",
                digits=5,
                pip_size=0.0001,
                contract_size=100_000.0,
                volume_min=0.01,
                volume_max=50.0,
                volume_step=0.01,
            )
        }

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        return {"EURUSD": Quote(symbol="EURUSD", bid=1.09995, ask=1.10005)}

    def positions(self) -> list:
        return []

    def pending_orders(self) -> list:
        return []

    def _submit(self, request: OrderRequest) -> OrderResult:
        if self.fail is not None:
            raise self.fail
        self.submitted.append(request)
        return OrderResult(
            broker="mt5",
            client_order_id=request.client_order_id,
            status=OrderStatus.FILLED,
            accepted=True,
            broker_order_id="9001",
            filled_volume=request.volume,
        )

    def modify_position(self, position_id, *, stop_price=None, target_price=None):
        raise NotImplementedError

    def close_position(self, position_id, volume=None):
        raise NotImplementedError

    def cancel_order(self, order_id):
        raise NotImplementedError

    def order_result(self, client_order_id):
        return None


def _execution(adapter, control=None) -> AccountExecutionEngine:
    return AccountExecutionEngine(
        adapter,
        ACCOUNT,
        store=InMemoryExecutionStore(),
        control=control or InMemoryExecutionControl(),
        config=settings(),
    )



def test_a_submitted_order_is_announced(clean_db, collected):
    outcome = _execution(FakeAdapter()).execute(signal(), context=context(), timeframe="H1")

    assert outcome.status == "filled"
    event, message, fields = collected.events[-1]
    assert event == "order_submitted"
    assert fields["symbol"] == "EURUSD"
    assert "filled" in message


def test_a_broker_refusal_is_announced(clean_db, collected):
    adapter = FakeAdapter(fail=BrokerRejected("market closed", code="MARKET_CLOSED"))
    outcome = _execution(adapter).execute(signal(), context=context(), timeframe="H1")

    assert outcome.status == "rejected"
    event, _message, fields = collected.events[-1]
    assert event == "order_rejected"
    assert fields["code"] == "MARKET_CLOSED"


def test_the_kill_switch_is_announced(clean_db, collected):
    control = InMemoryExecutionControl()
    control.halt("global", "operator halt")
    outcome = _execution(FakeAdapter(), control).execute(
        signal(), context=context(), timeframe="H1"
    )

    assert outcome.code == "KILL_SWITCH"
    assert collected.codes() == ["kill_switch"]
    assert collected.events[0][2]["reason"].startswith("operator halt")


def test_an_exposure_cap_is_announced(clean_db, collected):
    execution = _execution(FakeAdapter())
    execution.config = settings(max_gross_exposure_pct=1.0)

    outcome = execution.execute(signal(), context=context(), timeframe="H1")

    assert outcome.status == "blocked"
    assert outcome.code == "EXPOSURE_LIMIT"
    assert collected.codes() == ["exposure_blocked"]


# --- the notifier itself --------------------------------------------------


def test_a_disabled_notifier_sends_nothing_and_counts_it_as_sent_zero():
    notifier = Notifier(Settings(_env_file=None), sender=lambda text, chat: True)

    assert notifier.enabled is False
    assert notifier.send("order_submitted", "hello") is False
    assert notifier.sent == 0


def test_a_configured_notifier_delivers_through_the_injected_sender():
    config = Settings(_env_file=None, telegram_bot_token="123:abc", telegram_chat_id="42")
    sent: list[str] = []

    def sender(text: str, chat: str) -> bool:
        sent.append(text)
        return True

    notifier = Notifier(config, sender=sender)

    assert notifier.enabled is True
    assert notifier.send("order_submitted", "one lot", symbol="EURUSD") is True
    assert notifier.sent == 1
    assert sent and "symbol=EURUSD" in sent[0]


def test_a_failing_sender_is_counted_and_never_raised():
    config = Settings(_env_file=None, telegram_bot_token="123:abc", telegram_chat_id="42")

    def boom(text: str, chat: str) -> bool:
        raise RuntimeError("network down")

    notifier = Notifier(config, sender=boom)

    assert notifier.send("order_submitted", "x") is False
    assert notifier.failures == 1


def test_notify_async_queues_without_raising(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        notifications, "notify", lambda event, message, **fields: calls.append(event)
    )

    notifications.notify_async("engine_started", "started")
    # The daemon thread may not have run yet; the call itself must not raise.
    assert calls == [] or calls == ["engine_started"]
