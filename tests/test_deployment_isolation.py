"""Deployment isolation: this project must never be able to disturb MtaaGrid.

These are not style tests. The VPS runs the production MtaaGrid stack on ports
3000/3001/3002, and every one of these assertions encodes a way that deploying
`forex-autobot` could damage it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


def _executable_lines(text: str) -> list[str]:
    """Lines that can *do* something: no comments, no help prose, no heredocs.

    The audit script documents the commands it must never run ("never run
    docker system prune") and the nginx file warns against editing the MtaaGrid
    site. Prose is allowed to name those commands; code is not.
    """

    lines: list[str] = []
    in_heredoc = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if in_heredoc:
            if stripped == "EOF":
                in_heredoc = False
            continue
        if "<<'EOF'" in raw or '<<"EOF"' in raw:
            in_heredoc = True
            continue
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("say ") or stripped.startswith('say "'):
            continue
        lines.append(raw)
    return lines
COMPOSE = ROOT / "docker-compose.prod.yml"
ENV_EXAMPLE = ROOT / ".env.production.example"
AUDIT_SCRIPT = ROOT / "scripts" / "audit_host.sh"
NGINX = ROOT / "deploy" / "nginx" / "auto.mtaagrid.com.conf"


@pytest.fixture(scope="module")
def spec() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


def test_the_compose_project_has_its_own_name(spec):
    """Without an explicit name Compose uses the directory and may collide."""

    assert spec["name"] == "forex-autobot"


def test_no_volume_or_network_is_named_after_the_other_project(spec):
    assert list(spec["volumes"]) == ["forex_pg"]
    assert spec["networks"]["internal"]["name"] == "forex-internal"
    for name in list(spec["volumes"]) + [spec["networks"]["internal"]["name"]]:
        assert "mtaagrid" not in name.lower()


def test_the_database_credentials_default_to_this_project(spec):
    environment = spec["services"]["db"]["environment"]
    assert environment["POSTGRES_DB"] == "${POSTGRES_DB:-forex}"
    assert environment["POSTGRES_USER"] == "${POSTGRES_USER:-forex}"
    # The URL the app builds must not fall back to the other project's database.
    app_env = spec["services"]["app"]["environment"]
    assert "mtaagrid" not in app_env["DATABASE_URL"].lower()


def test_the_database_is_not_published_on_the_host(spec):
    """A published Postgres port is how one project reads another's data."""

    assert "ports" not in spec["services"]["db"]


def test_the_api_binds_loopback_on_a_port_mtaagrid_does_not_use(spec):
    ports = spec["services"]["app"]["ports"]
    assert ports == ["127.0.0.1:8010:8000"]
    for reserved in ("3000", "3001", "3002"):
        assert f":{reserved}:" not in ports[0]


def test_every_service_has_a_memory_limit_and_a_healthcheck(spec):
    for name, service in spec["services"].items():
        assert service.get("mem_limit"), f"{name} has no mem_limit"
        assert service.get("healthcheck"), f"{name} has no healthcheck"


def test_the_api_container_is_least_privilege(spec):
    app = spec["services"]["app"]
    assert app["read_only"] is True
    assert "no-new-privileges:true" in app["security_opt"]
    assert app["restart"] == "unless-stopped"


def test_no_service_publishes_a_database_or_worker_port(spec):
    for name, service in spec["services"].items():
        for mapping in service.get("ports", []):
            assert mapping.startswith("127.0.0.1:"), f"{name} exposes {mapping}"


def test_the_production_env_template_is_fail_safe():
    text = ENV_EXAMPLE.read_text()
    values = {}
    for line in text.splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()

    assert values["APP_ENV"] == "production"
    # Authentication is mandatory in production; preflight fails without it.
    assert values["API_AUTH_ENABLED"] == "true"
    # Nothing that can reach money or a broker is armed in the first deployment.
    assert values["TRADING_MODE"] == "paper"
    assert values["LIVE_TRADING_ENABLED"] == "false"
    assert values["EXECUTION_LAYER_ENABLED"] == "false"
    assert values["EXECUTION_ENABLED"] == "false"
    assert values["MT5_ENABLED"] == "false"
    assert values["MT5_LIVE_TRADING_ENABLED"] == "false"
    assert values["CTRADER_EXECUTION_ENABLED"] == "false"
    assert values["ENGINE_RUNNER"] == "process"


def test_the_production_env_template_holds_no_real_secret():
    """Every secret must still be a placeholder, or the file leaks a key."""

    placeholder = re.compile(r"^<.*>$|^$")
    for line in ENV_EXAMPLE.read_text().splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if not re.search(r"(PASSWORD|_KEY|TOKEN|SECRET)$", key):
            continue
        assert placeholder.match(value), f"{key} looks like a real secret"


def test_the_host_audit_script_is_read_only():
    """The audit must not be able to change the host it inspects."""

    code = "\n".join(_executable_lines(AUDIT_SCRIPT.read_text()))
    forbidden = [
        r"\bapt(-get)?\s+(install|remove|upgrade)",
        r"\bdnf\s+install",
        r"\bdocker\s+(system|volume|network)\s+prune",
        r"\bdocker\s+(stop|rm|kill)\b",
        r"\bdocker compose\s+(down|up|restart|rm)\b",
        r"\bsystemctl\s+(restart|stop|disable|enable)\b",
        r"\brm\s+-[rf]",
        r"\bmkdir\b",
        r"\bufw\s+(allow|deny|delete|enable|disable)",
        r"\bcrontab\s+-[re]",
        r">\s*/(etc|opt|var)",
    ]
    for pattern in forbidden:
        assert not re.search(pattern, code), f"audit script can change the host: {pattern}"


def test_the_nginx_site_is_a_separate_hostname_not_the_mtaagrid_site():
    text = NGINX.read_text()
    code = "\n".join(_executable_lines(text))
    assert "server_name auto.mtaagrid.com;" in text
    assert "sites-available/mtaagrid" not in code
    # It must proxy to this project's port, not to MtaaGrid's API port.
    assert "127.0.0.1:8010" in text
    assert "127.0.0.1:3002" not in text
    # TLS and rate limiting are part of the file, not an afterthought.
    assert "listen 443 ssl;" in text
    assert "limit_req" in text
