"""Resetting a settings section must not change the deployment's data source.

A reset removes an operator override. It does not impose the schema's placeholder
values — and ``market_data.provider`` has the most dangerous placeholder in the
file: ``synthetic``. A reset that fell back to it would move a ctrader deployment
onto generated bars, which every account scope then reads.

Found in the browser: switching the provider from the Market Intelligence panel and
then pressing reset left the console serving ``synthetic`` bars, and the live
``Settings`` object had already been mutated, so the "deployment default" also read
back as synthetic. The deployment values are now captured at construction, before
``_apply`` can write to that object.
"""

from __future__ import annotations

import pytest

from app.config import Settings
from app.db.models import AppSetting
from app.db.database import SessionLocal
from app.runtime_config.service import RuntimeConfig


def _clear_settings_rows() -> None:
    session = SessionLocal()
    try:
        session.query(AppSetting).delete()
        session.commit()
    finally:
        session.close()


def _deployment() -> Settings:
    """A deployment configured for the real feed, like the one this was found on."""

    return Settings(
        _env_file=None,
        market_data_provider="ctrader",
        ctrader_api_approved=True,
        ctrader_transport_enabled=True,
        #: ``ctrader_credentials_present`` is derived, not settable: give it real
        #: values so the cross-field rule that guards the provider is satisfied.
        ctrader_client_id="test-client",
        ctrader_client_secret="test-secret",
        ctrader_access_token="test-token",
        default_symbol="GBPUSD",
        default_timeframe="H4",
    )


@pytest.fixture()
def runtime(clean_db):
    _clear_settings_rows()
    local = RuntimeConfig(config=_deployment())
    local.load()
    yield local
    _clear_settings_rows()


def test_a_reset_keeps_the_deployment_provider(runtime):
    """The whole point: reset removes the override, not the real feed."""

    runtime.update_section("market_data", {"provider": "synthetic"}, actor="test")
    assert runtime.document().market_data.provider == "synthetic"

    result = runtime.reset_section("market_data", actor="test")

    assert result["values"]["provider"] == "ctrader"
    assert runtime.document().market_data.provider == "ctrader"


def test_a_reset_keeps_the_deployment_instrument_defaults(runtime):
    runtime.update_section("general", {"default_symbol": "USDJPY"}, actor="test")

    result = runtime.reset_section("general", actor="test")

    assert result["values"]["default_symbol"] == "GBPUSD"
    assert result["values"]["default_timeframe"] == "H4"


def test_a_reset_still_clears_policy_values(runtime):
    """Fields that are only policy return to their schema default, as before."""

    runtime.update_section("risk", {"risk_per_trade_pct": 0.5}, actor="test")

    result = runtime.reset_section("risk", actor="test")

    assert result["values"]["risk_per_trade_pct"] != 0.5


def test_the_deployment_baseline_does_not_follow_an_appleid_override(runtime):
    """``_apply`` writes back onto the live Settings object; the baseline must not follow it."""

    runtime.update_section("market_data", {"provider": "synthetic"}, actor="test")
    assert runtime.config.market_data_provider == "synthetic"

    assert runtime.deployment_baseline("market_data")["provider"] == "ctrader"
