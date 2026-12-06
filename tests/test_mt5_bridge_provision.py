"""The cloud-bridge provisioner: secrets, the live switch, and idempotency.

Provisioning a gateway on a cloud VM is where two avoidable mistakes live: a weak
shared secret (the bridge is an order-placement surface) and a live switch turned
on by an installer flag nobody meant. Both are decided in
``bridge/mt5_bridge/provision.py`` and asserted here, on Linux, without Windows.

The strongest test is near the end: the rendered file is loaded back through the
bridge's **real** ``BridgeSettings``, so an env-var typo in the template fails
here rather than at start-up on the cloud host.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

BRIDGE_ROOT = Path(__file__).resolve().parent.parent / "bridge"
if str(BRIDGE_ROOT) not in sys.path:
    sys.path.insert(0, str(BRIDGE_ROOT))

from mt5_bridge.provision import (  # noqa: E402
    MIN_TOKEN_LENGTH,
    ProvisionError,
    ProvisionRequest,
    client_env_lines,
    generate_token,
    main,
    plan,
    public_url,
    render_env,
    write_env,
)
from mt5_bridge.settings import BridgeSettings  # noqa: E402


def request(**overrides) -> ProvisionRequest:
    values = dict(
        symbols=("EURUSD", "GBPUSD"),
        allowed_servers=("EGM Securities-Demo",),
        host="10.0.0.5",
        port=8765,
        behind_tls_proxy=True,
    )
    values.update(overrides)
    return ProvisionRequest(**values)


def _token_in(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("MT5_BRIDGE_TOKEN="):
            return line.split("=", 1)[1]
    raise AssertionError("no token in the env file")


def test_a_generated_token_is_long_and_unique():
    first = generate_token()
    second = generate_token()

    assert len(first) >= 48 > MIN_TOKEN_LENGTH
    assert first != second
    assert all(character.isalnum() or character in "-_" for character in first)


def test_a_short_supplied_token_is_refused():
    with pytest.raises(ProvisionError) as excinfo:
        render_env(request(token="too-short"))

    assert excinfo.value.code == "TOKEN_TOO_SHORT"


def test_an_empty_token_is_generated_rather_than_written_blank():
    body = render_env(request())

    line = next(row for row in body.splitlines() if row.startswith("MT5_BRIDGE_TOKEN="))
    assert len(line.split("=", 1)[1]) >= 48


def test_the_live_switch_needs_two_keys():
    with pytest.raises(ProvisionError) as excinfo:
        render_env(request(allow_live=True))

    assert excinfo.value.code == "LIVE_CONFIRMATION_REQUIRED"
    assert "--confirm-live" in str(excinfo.value)


def test_live_is_written_only_with_both_keys_and_says_so():
    result = plan(request(allow_live=True, confirm_live=True))

    assert result["allow_live"] is True
    assert result["live_armed_in_two_keys"] is True
    assert "MT5_BRIDGE_ALLOW_LIVE=true" in render_env(
        request(allow_live=True, confirm_live=True)
    )
    assert "MT5_BRIDGE_ALLOW_LIVE=false" in render_env(request())


def test_the_plan_never_carries_the_token():
    settings = request(token="a" * 40)

    payload = json.dumps(plan(settings))

    assert "a" * 40 not in payload
    assert plan(settings)["token_length"] == 40
    assert len(plan(settings)["token_fingerprint"]) == 12
    assert client_env_lines("https://bridge.example.com", "a" * 40)[-1] == (
        "MT5_BRIDGE_TOKEN=" + "a" * 40
    )


def test_an_exposed_bind_without_tls_is_called_out():
    plain = plan(request(behind_tls_proxy=False))
    proxied = plan(request(behind_tls_proxy=True))

    assert any("TLS proxy" in note for note in plain["notes"])
    assert not any("TLS proxy" in note for note in proxied["notes"])
    assert proxied["public_url"] == "https://10.0.0.5"
    assert public_url(request(host="127.0.0.1", behind_tls_proxy=False)) == (
        "http://127.0.0.1:8765"
    )


def test_a_wildcard_bind_does_not_become_a_client_url():
    """``0.0.0.0`` is not a dialable address; never paste it into an env file."""

    wildcard = plan(request(host="0.0.0.0", behind_tls_proxy=False))

    assert wildcard["public_url"] == "http://<bridge-host>:8765"
    assert any("wildcard" in note for note in wildcard["notes"])


def test_terminal_path_must_live_under_the_root():
    with pytest.raises(ProvisionError) as excinfo:
        render_env(
            request(
                terminal_root="/srv/terminals",
                terminal_path="/opt/one/terminal64.exe",
            )
        )

    assert excinfo.value.code == "TERMINAL_PATH_OUTSIDE_ROOT"


def test_a_symbol_suffix_must_include_its_separator():
    with pytest.raises(ProvisionError) as excinfo:
        render_env(request(symbol_suffix="r"))

    assert excinfo.value.code == "SYMBOL_SUFFIX_INVALID"


def test_no_symbols_is_refused():
    with pytest.raises(ProvisionError) as excinfo:
        render_env(request(symbols=()))

    assert excinfo.value.code == "SYMBOLS_EMPTY"


def test_write_is_idempotent_and_keeps_the_token(tmp_path):
    target = tmp_path / ".env.bridge"
    first = write_env(request(), env_file=target)
    first_token = _token_in(target)

    second = write_env(request(host="10.0.0.9"), env_file=target)

    assert first["written"] is True
    assert first["token_reused"] is False
    assert second["written"] is True
    assert second["token_reused"] is True
    assert second["token_rotated"] is False
    assert _token_in(target) == first_token
    assert "MT5_BRIDGE_HOST=10.0.0.9" in target.read_text(encoding="utf-8")


def test_rotation_replaces_the_token_only_when_asked(tmp_path):
    target = tmp_path / ".env.bridge"
    write_env(request(), env_file=target)
    before = _token_in(target)

    result = write_env(request(), env_file=target, rotate_token=True)

    assert result["token_rotated"] is True
    assert _token_in(target) != before


def test_the_file_is_private_on_posix(tmp_path):
    target = tmp_path / ".env.bridge"

    write_env(request(), env_file=target)

    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_the_written_file_matches_the_token_the_report_described(tmp_path):
    """Regression: the report and the file must describe the *same* secret.

    ``plan`` and ``render_env`` both resolve an empty token, so a missing
    resolve step produced a fingerprint for a token that was never written.
    """

    target = tmp_path / ".env.bridge"

    result = write_env(request(), env_file=target)

    written = _token_in(target)
    expected = hashlib.sha256(written.encode("utf-8")).hexdigest()[:12]
    assert result["token_fingerprint"] == expected
    assert result["token_length"] == len(written)


def test_a_dry_run_writes_nothing(tmp_path):
    target = tmp_path / ".env.bridge"

    result = write_env(request(), env_file=target, dry_run=True)

    assert result["written"] is False
    assert not target.exists()


def test_the_rendered_file_loads_through_the_real_bridge_settings(tmp_path, monkeypatch):
    """An env-var typo in the template must fail here, not on the cloud host.

    ``monkeypatch.delenv`` is not a convenience: the suite's own environment sets
    several ``MT5_*`` variables to empty strings, and pydantic-settings ranks a
    real environment variable above the dotenv file. Removing them lets the test
    read the file the way the cloud host would.
    """

    for name in (
        "MT5_BRIDGE_TOKEN",
        "MT5_BRIDGE_HOST",
        "MT5_BRIDGE_PORT",
        "MT5_BRIDGE_SYMBOLS",
        "MT5_BRIDGE_ALLOWED_SERVERS",
        "MT5_BRIDGE_MAX_SESSIONS",
        "MT5_BRIDGE_IDLE_TTL_SECONDS",
        "MT5_BRIDGE_TERMINAL_ROOT",
        "MT5_BRIDGE_ALLOW_LIVE",
        "MT5_SYMBOL_SUFFIX",
        "MT5_LOGIN",
        "MT5_PASSWORD",
        "MT5_SERVER",
    ):
        monkeypatch.delenv(name, raising=False)

    target = tmp_path / ".env.bridge"
    write_env(
        request(
            symbols=("EURUSD", "XAUUSD"),
            allowed_servers=("EGM Securities-Demo", "EGM Securities"),
            symbol_suffix=".r",
            allow_live=True,
            confirm_live=True,
        ),
        env_file=target,
    )

    settings = BridgeSettings(_env_file=target)
    settings.require_usable()

    assert settings.mt5_bridge_token.get_secret_value() == _token_in(target)
    # ``broker_symbols`` applies the configured suffix, which proves both the
    # symbol list and MT5_SYMBOL_SUFFIX reached the real schema.
    assert settings.broker_symbols() == ("EURUSD.r", "XAUUSD.r")
    assert settings.allowed_servers == ("EGM Securities-Demo", "EGM Securities")
    assert settings.mt5_symbol_suffix == ".r"
    assert settings.mt5_bridge_allow_live is True
    assert settings.mt5_login == ""
    assert settings.mt5_password.get_secret_value() == ""


def test_the_cli_checks_by_default_and_writes_nothing(tmp_path, capsys):
    target = tmp_path / ".env.bridge"

    assert main(["--env-file", str(target)]) == 0
    assert not target.exists()
    assert "fingerprint" in capsys.readouterr().out


def test_the_cli_refuses_live_without_confirmation(tmp_path):
    target = tmp_path / ".env.bridge"

    assert main(["--env-file", str(target), "--allow-live"]) == 1
    assert not target.exists()


def test_the_cli_writes_and_prints_the_token_once(tmp_path, capsys):
    target = tmp_path / ".env.bridge"

    assert main(["--env-file", str(target), "--apply", "--print-token"]) == 0
    printed = capsys.readouterr().out
    token = _token_in(target)

    assert f"MT5_BRIDGE_TOKEN={token}" in printed
    assert "MT5_SIMULATED=false" in printed
    # ...and nowhere in the machine-readable report.
    assert main(["--env-file", str(target), "--json"]) == 0
    assert token not in capsys.readouterr().out
