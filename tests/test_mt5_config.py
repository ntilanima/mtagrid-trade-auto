"""MT5 configuration: a missing value must mean *disabled*, never "assume demo"."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_the_connector_is_off_when_nothing_is_configured():
    config = Settings()

    assert config.mt5_enabled is False
    assert config.mt5_environment == "unset"
    assert config.mt5_connector_ready is False


def test_a_demo_environment_is_ready_only_when_switched_on():
    assert Settings(mt5_enabled=True, mt5_environment="demo").mt5_connector_ready is True
    assert Settings(mt5_enabled=False, mt5_environment="demo").mt5_connector_ready is False


def test_an_unset_environment_is_not_treated_as_demo():
    config = Settings(mt5_enabled=True)

    assert config.mt5_environment == "unset"
    assert config.mt5_connector_ready is False


def test_a_live_environment_is_never_ready():
    config = Settings(mt5_enabled=True, mt5_environment="live")

    assert config.mt5_connector_ready is False


def test_enabling_mt5_live_trading_refuses_to_boot():
    """There is no live MT5 path, so the honest answer is a refusal at start-up."""

    with pytest.raises(ValidationError) as excinfo:
        Settings(mt5_live_trading_enabled=True)

    assert "MT5_LIVE_TRADING_ENABLED" in str(excinfo.value)


def test_the_live_flag_defaults_to_false():
    assert Settings().mt5_live_trading_enabled is False


def test_an_unknown_environment_value_is_rejected():
    with pytest.raises(ValidationError):
        Settings(mt5_environment="production")


@pytest.mark.parametrize("value", [0, 0.5, 301])
def test_the_connection_timeout_is_bounded(value):
    with pytest.raises(ValidationError):
        Settings(mt5_connection_timeout=value)


@pytest.mark.parametrize("value", [0, 0.5, 301])
def test_the_heartbeat_interval_is_bounded(value):
    with pytest.raises(ValidationError):
        Settings(mt5_heartbeat_interval=value)


def test_a_real_terminal_is_required_only_when_simulation_is_off():
    assert Settings(mt5_simulated=True).mt5_uses_real_terminal is False
    assert Settings(mt5_simulated=False).mt5_uses_real_terminal is True
