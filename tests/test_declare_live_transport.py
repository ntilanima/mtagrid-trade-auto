"""The live-transport declaration refuses to half-declare.

The script owns a switch that can be flipped into a *broken* state: the deployment
cTrader adapter also serves market data, so pointing it at a live host while the
stored token belongs to a demo account replaces a working feed with an
authentication failure. These tests pin the refusals, the reversibility and the
"no writes unless every precondition holds" rule.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "declare_live_transport.py"


def _script():
    spec = importlib.util.spec_from_file_location("declare_live_transport", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _config(**overrides):
    base = dict(
        live_trading_permitted=True,
        live_blocking_reasons=[],
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_credentials_present=True,
        ctrader_account_id="99000123",
        ctrader_token_expires_at=datetime.now(timezone.utc) + timedelta(days=10),
        mt5_enabled=True,
        mt5_bridge_url="http://windows-host:8765",
        mt5_bridge_token=SimpleNamespace(get_secret_value=lambda: "bridge-token"),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_a_complete_ctrader_declaration_names_the_exact_changes():
    result = _script().assess(_config(), "ctrader")

    assert result["ok"] is True
    assert result["changes"] == {
        "CTRADER_IS_DEMO": "false",
        "CTRADER_HOST": "live.ctraderapi.com",
    }
    # The shared-adapter warning is always present, because that is the trap.
    assert any("market data" in note for note in result["notes"])


def test_the_conjunction_is_a_blocker_not_a_warning():
    result = _script().assess(
        _config(live_trading_permitted=False, live_blocking_reasons=["APP_ENV must be staging"]),
        "ctrader",
    )

    assert result["ok"] is False
    assert any("conjunction" in blocker for blocker in result["blockers"])


def test_an_expired_token_blocks_the_ctrader_declaration():
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    result = _script().assess(_config(ctrader_token_expires_at=past), "ctrader")

    assert result["ok"] is False
    assert any("expired" in blocker for blocker in result["blockers"])


def test_a_missing_windows_gateway_blocks_the_mt5_declaration():
    result = _script().assess(_config(mt5_bridge_url=""), "mt5")

    assert result["ok"] is False
    joined = " ".join(result["blockers"])
    assert "MT5_BRIDGE_URL" in joined
    assert result["changes"] == {
        "MT5_ENVIRONMENT": "live",
        "MT5_LIVE_TRADING_ENABLED": "true",
    }


def test_mt5_needs_its_bridge_token_as_well_as_its_url():
    config = _config(mt5_bridge_token=SimpleNamespace(get_secret_value=lambda: "  "))
    result = _script().assess(config, "mt5")

    assert result["ok"] is False
    assert any("MT5_BRIDGE_TOKEN" in blocker for blocker in result["blockers"])


def test_rewrite_env_replaces_appends_and_keeps_a_backup(tmp_path, monkeypatch):
    script = _script()
    env = tmp_path / ".env"
    env.write_text(
        "# keep this comment\nCTRADER_IS_DEMO=true\nCTRADER_HOST=demo.ctraderapi.com\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(script, "BACKUPS", tmp_path / "backups")

    backup = script.rewrite_env(
        env,
        {"CTRADER_IS_DEMO": "false", "CTRADER_HOST": "live.ctraderapi.com", "EXTRA": "1"},
        label="live-ctrader",
    )

    text = env.read_text(encoding="utf-8")
    assert "# keep this comment" in text
    assert "CTRADER_IS_DEMO=false" in text
    assert "CTRADER_HOST=live.ctraderapi.com" in text
    assert "EXTRA=1" in text, "a missing key is appended, not dropped"
    assert "CTRADER_IS_DEMO=true" not in text
    assert backup is not None and backup.is_file()
    assert backup.read_text(encoding="utf-8").startswith("# keep this comment")


def test_rewrite_env_is_idempotent_and_returns_no_backup(tmp_path, monkeypatch):
    script = _script()
    env = tmp_path / ".env"
    env.write_text("MT5_ENVIRONMENT=demo\nMT5_LIVE_TRADING_ENABLED=false\n", encoding="utf-8")
    monkeypatch.setattr(script, "BACKUPS", tmp_path / "backups")

    first = script.rewrite_env(env, script.MT5_LIVE, label="live-mt5")
    second = script.rewrite_env(env, script.MT5_LIVE, label="live-mt5")

    assert first is not None
    assert second is None, "nothing to write means no backup and no rewrite"
    assert "MT5_ENVIRONMENT=live" in env.read_text(encoding="utf-8")


def test_apply_is_refused_while_the_deployment_does_not_permit_live(tmp_path, monkeypatch):
    """The test environment is locked, so --apply must exit non-zero and write nothing."""

    script = _script()
    env = tmp_path / ".env"
    env.write_text("CTRADER_IS_DEMO=true\nCTRADER_HOST=demo.ctraderapi.com\n", encoding="utf-8")
    monkeypatch.setattr(script, "ENV_PATH", env)
    monkeypatch.setattr(script, "BACKUPS", tmp_path / "backups")

    assert script.main(["--broker", "ctrader", "--apply"]) == 1
    assert env.read_text(encoding="utf-8") == (
        "CTRADER_IS_DEMO=true\nCTRADER_HOST=demo.ctraderapi.com\n"
    )


def test_revert_puts_the_demo_declaration_back(tmp_path, monkeypatch):
    script = _script()
    env = tmp_path / ".env"
    env.write_text("CTRADER_IS_DEMO=false\nCTRADER_HOST=live.ctraderapi.com\n", encoding="utf-8")
    monkeypatch.setattr(script, "BACKUPS", tmp_path / "backups")

    script.rewrite_env(env, script.CTRADER_DEMO, label="revert-ctrader")

    text = env.read_text(encoding="utf-8")
    assert "CTRADER_IS_DEMO=true" in text
    assert "CTRADER_HOST=demo.ctraderapi.com" in text
