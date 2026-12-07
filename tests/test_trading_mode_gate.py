"""M0 — ``TRADING_MODE`` is a control, not a label.

The audit (P0-2) found that **no execution path read** ``TRADING_MODE``: a
deployment could say ``paper`` and still carry a live execution environment, and
this host did exactly that (``TRADING_MODE=paper`` beside
``EXECUTION_ENVIRONMENT=live``, ``LIVE_TRADING_ENABLED=true``). The label decided
nothing; the environment decided everything.

Three independent guards now exist, and every one of them is asserted here:

1. ``Settings.paper_live_conflict_reasons`` — the contradiction, named;
2. ``validate_safety`` — refuses to boot it (and ``is_safe`` is false);
3. ``ExecutionAuthorisation`` — refuses a live order *at submission*, even when
   every layer gate and every AM-1 condition holds.

Guard 3 is deliberately redundant with guard 2: boot validation can be bypassed by
a test harness or a future entrypoint, a submission-time check cannot.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timezone

import pytest

from app.broker.errors import LiveTradingRefused
from app.broker.models import Environment, ExecutionMode
from app.broker.mt5 import MT5Adapter
from app.config import LIVE_ACKNOWLEDGEMENT_PHRASE, Settings
from app.execution.authorisation import ExecutionAuthorisation
from app.execution.control import InMemoryExecutionControl
from app.execution.engine import ExecutionEngine
from app.execution.state import InMemoryExecutionStore
from app.safety import SafetyViolation, safety_status, validate_safety
from app.strategies.base import TradeSignal

BAR_TIME = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)


def _key() -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(b"m0-test").digest()).decode()


#: Everything a staging/production deployment must already satisfy.
PRODUCTION_BASE = dict(
    _env_file=None,
    app_env="production",
    api_auth_enabled=True,
    api_key="k" * 32,
    rate_limit_enabled=True,
    security_headers_enabled=True,
    allowed_hosts="console.example.com",
    database_url="postgresql+psycopg://user:pass@localhost/mtaagrid",
    credential_encryption_key=_key(),
    cors_allowed_origins="https://console.example.com",
)

LIVE_CONDITIONS = dict(
    live_trading_enabled=True,
    execution_layer_enabled=True,
    execution_environment="live",
    live_trading_acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE,
)


def live_capable_config(**overrides) -> Settings:
    """A deployment where every live condition holds — the audit's situation."""

    values = dict(PRODUCTION_BASE)
    values.update(LIVE_CONDITIONS)
    values.update(overrides)
    return Settings(**values)


def make_signal() -> TradeSignal:
    entry = 1.0850
    risk = 0.0020
    return TradeSignal(
        strategy="ema_trend_rsi_adx",
        symbol="EURUSD",

        timeframe="H1",
        direction="BUY",
        bar_time=BAR_TIME,
        entry_price=entry,
        stop_price=entry - risk,
        target_price=entry + 2 * risk,
        atr=0.003,
        rsi=55.0,
        adx=28.0,
        reasons=("m0-gate-test",),
    )


# 1 — the contradiction is named -------------------------------------------------
def test_a_paper_label_beside_a_live_environment_is_reported():
    config = live_capable_config(trading_mode="paper")

    conflicts = config.paper_live_conflict_reasons
    assert conflicts, "a paper label with a live execution environment must be a conflict"
    assert "EXECUTION_ENVIRONMENT=live" in conflicts[0]
    assert "TRADING_MODE=paper" in conflicts[0]


def test_the_two_settings_agreeing_is_not_a_conflict():
    assert live_capable_config(trading_mode="live").paper_live_conflict_reasons == []
    # A plain paper deployment is the ordinary development posture and stays quiet.
    assert Settings(_env_file=None, trading_mode="paper").paper_live_conflict_reasons == []


# 2 — and it refuses to boot ----------------------------------------------------
def test_the_contradiction_refuses_to_boot():
    config = live_capable_config(trading_mode="paper")

    with pytest.raises(SafetyViolation) as caught:
        validate_safety(config)
    assert "EXECUTION_ENVIRONMENT=live" in str(caught.value)
    assert config.is_safe is False


def test_the_status_payload_names_the_contradiction_instead_of_hiding_it():
    payload = safety_status(live_capable_config(trading_mode="paper"))

    assert payload["paper_live_conflict_reasons"]
    # The conjunction itself is still satisfied — that is the whole problem, so the
    # payload must show both facts rather than collapsing them into one "no".
    assert payload["live_trading_permitted"] is True


# 3 — and a live order is refused at submission --------------------------------
def test_real_money_authorised_with_a_paper_label_permits_nothing():
    authorisation = ExecutionAuthorisation.from_settings(
        live_capable_config(trading_mode="paper")
    )

    assert authorisation.live_allowed is True, "the deployment is authorised for real money…"
    assert authorisation.trading_mode_allows_live is False, "…but is not labelled live"
    assert authorisation.live_execution_allowed is False
    assert authorisation.permits(ExecutionMode.LIVE) is False
    with pytest.raises(LiveTradingRefused) as caught:
        authorisation.require(ExecutionMode.LIVE)
    assert caught.value.code == "TRADING_MODE_LOCKED"


def test_a_live_label_with_the_conjunction_still_permits_live():
    """The gate must not be a wall: the honest configuration still works."""

    authorisation = ExecutionAuthorisation.from_settings(
        live_capable_config(trading_mode="live")
    )

    assert authorisation.live_execution_allowed is True
    assert authorisation.permits(ExecutionMode.LIVE) is True
    authorisation.require(ExecutionMode.LIVE)  # must not raise


def test_an_authorisation_object_built_without_a_label_cannot_authorise_real_money():
    """The dataclass default is the safe one, so a forgetful caller fails closed."""

    authorisation = ExecutionAuthorisation(
        layer_enabled=True,
        environment=Environment.LIVE,
        acknowledgement_ok=True,
        live_permitted=True,
    )

    assert authorisation.trading_mode == "paper"
    assert authorisation.live_execution_allowed is False


def test_the_engine_refuses_a_live_submission_when_the_label_is_paper(clean_db):
    """The gate lives in the submit path, not only in configuration."""

    config = live_capable_config(trading_mode="paper", mt5_simulated=True)
    adapter = MT5Adapter(config)
    adapter.connect()
    engine = ExecutionEngine(
        {"mt5": adapter},
        store=InMemoryExecutionStore(),
        authorisation=ExecutionAuthorisation.from_settings(config),
        config=config,
        control=InMemoryExecutionControl(),
        mode=ExecutionMode.LIVE,
    )

    with pytest.raises(LiveTradingRefused) as caught:
        engine.submit(make_signal())

    assert caught.value.code == "TRADING_MODE_LOCKED"
    assert engine.positions("mt5") == [], "no position may exist after a refusal"


def test_the_description_reports_both_the_authorisation_and_the_possibility():
    described = ExecutionAuthorisation.from_settings(
        live_capable_config(trading_mode="paper")
    ).describe()

    assert described["live_allowed"] is True
    assert described["live_execution_allowed"] is False
    assert described["trading_mode"] == "paper"
    assert described["trading_mode_allows_live"] is False
    # What the engine would actually do right now.
    assert described["permits_orders"] is False

