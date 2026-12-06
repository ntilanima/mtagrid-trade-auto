from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError

from app.broker.ctrader import (
    CTraderMockProvider,
    CTraderNotAuthorised,
    CTraderReadOnlyProvider,
)
from app.config import Settings
from app.observability.logging import RedactionFilter, scrub_text
from app.safety import FORBIDDEN_REQUEST_PATTERN, SafetyViolation, safety_status, validate_safety


def base_config(**overrides) -> Settings:
    values = dict(_env_file=None, account_balance=10_000)
    values.update(overrides)
    return Settings(**values)


def test_live_trading_flag_is_rejected_at_configuration_time():
    with pytest.raises(ValidationError):
        base_config(live_trading_enabled=True)


def test_execution_flag_is_rejected_at_configuration_time():
    with pytest.raises(ValidationError):
        base_config(execution_enabled=True)


def test_live_mode_is_a_label_that_needs_the_conjunction():
    """AM-2: ``TRADING_MODE=live`` is representable, but never on its own.

    Before AM-2 the value was unrepresentable (``Literal["research","paper"]``).
    It is now accepted *only* while every live condition holds, so a deployment
    cannot wear the live label while it would refuse a live order.
    """

    with pytest.raises(ValidationError) as excinfo:
        base_config(trading_mode="live")

    assert "TRADING_MODE=live" in str(excinfo.value)
    # The label is legal on a deployment that really is live; that path is
    # covered by tests/test_live_brokers.py with the full conjunction.
    assert Settings(_env_file=None, trading_mode="paper").trading_mode == "paper"
    assert Settings(_env_file=None, trading_mode="research").trading_mode == "research"


def test_validate_safety_rejects_bypassed_flags():
    broken = base_config().model_copy(update={"live_trading_enabled": True})
    with pytest.raises(SafetyViolation):
        validate_safety(broken)


def test_validate_safety_rejects_non_demo_ctrader():
    broken = base_config(ctrader_api_approved=True).model_copy(update={"ctrader_is_demo": False})
    with pytest.raises(SafetyViolation):
        validate_safety(broken)


def test_safety_status_is_explicit():
    status = safety_status(base_config())
    assert status["live_trading_enabled"] is False
    assert status["execution_enabled"] is False
    assert status["order_placement_available"] is False
    assert status["simulated_only"] is True


def test_forbidden_paths_are_matched():
    for path in ("/api/orders", "/live", "/api/execute", "/api/funding", "/api/withdraw"):
        assert FORBIDDEN_REQUEST_PATTERN.search(path), path
    for path in ("/api/paper/positions", "/api/candles", "/api/analysis/scan", "/health"):
        assert not FORBIDDEN_REQUEST_PATTERN.search(path), path


def test_scrub_text_redacts_credentials():
    message = "connect token=abc123secret client_secret: supersecret Authorization=Bearer eyJhbGciOi"
    cleaned = scrub_text(message)
    assert "abc123secret" not in cleaned
    assert "supersecret" not in cleaned
    assert "eyJhbGciOi" not in cleaned
    assert "REDACTED" in cleaned


def test_redaction_filter_cleans_log_records():
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="access_token=%s",
        args=("tok_live_123",),
        exc_info=None,
    )
    RedactionFilter().filter(record)
    assert "tok_live_123" not in record.getMessage()


def test_ctrader_mock_is_labelled_simulated():
    provider = CTraderMockProvider(base_config())
    assert provider.is_synthetic is True
    frame = provider.fetch_candles("EURUSD", "H1", limit=20)
    assert frame["source"].unique().tolist() == ["ctrader-mock"]
    assert provider.health().simulated is True


def test_ctrader_read_only_adapter_requires_approval():
    with pytest.raises(CTraderNotAuthorised):
        CTraderReadOnlyProvider(base_config(ctrader_api_approved=False))


def test_ctrader_adapter_has_no_order_capability():
    adapter = CTraderReadOnlyProvider(
        base_config(
            ctrader_api_approved=True,
            ctrader_client_id="client",
            ctrader_client_secret="secret",
            ctrader_access_token="token",
        )
    )
    assert adapter.SUPPORTS_ORDER_PLACEMENT is False
    for method in ("place_order", "new_order", "close_position", "modify_position", "withdraw"):
        assert not hasattr(adapter, method)


def test_account_balance_alias_still_works():
    config = Settings(_env_file=None, ACCOUNT_BALANCE_KES=1234.0)  # type: ignore[call-arg]
    assert config.account_balance == pytest.approx(1234.0)
