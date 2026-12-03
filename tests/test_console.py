"""The React operator console is served safely at /app.

These tests do not assert the bundle's contents (it is a build artefact); they
assert the deployment contract: the shell is public, the API behind it is not,
and a missing build fails with instructions instead of a stack trace.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr

from app.config import settings

DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
API_KEY = "console-test-key-0123456789abcdef"


def test_the_console_shell_is_served(client):
    response = client.get("/app")
    assert response.status_code == 200
    body = response.text
    assert "MtaaGrid" in body or "Operator console not built" in body


def test_the_console_never_exposes_api_data_without_a_key(client, monkeypatch):
    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr(API_KEY))
    monkeypatch.setattr(settings, "api_key_previous", SecretStr(""))

    # The shell and its static assets must load before a key can be entered.
    assert client.get("/app").status_code == 200
    # Every data route behind it still refuses.
    for path in ("/api/status", "/api/meta", "/api/paper/account"):
        assert client.get(path).status_code == 401, path
    # And a key opens them.
    assert client.get("/api/status", headers={"X-API-Key": API_KEY}).status_code == 200


def test_the_console_assets_are_public_when_the_bundle_exists(client, monkeypatch):
    index = DIST / "index.html"
    if not index.is_file():
        # No bundle on this machine: the API still explains how to build it.
        assert "not built" in client.get("/app").text.lower()
        return

    monkeypatch.setattr(settings, "api_auth_enabled", True)
    monkeypatch.setattr(settings, "api_key", SecretStr(API_KEY))
    html = client.get("/app").text
    marker = "/app/assets/"
    assert marker in html
    asset = html.split(marker, 1)[1].split('"', 1)[0]
    response = client.get(f"/app/assets/{asset}")
    assert response.status_code == 200
    assert "javascript" in response.headers.get("content-type", "")


def test_the_console_is_listed_in_the_api_index(client):
    body = client.get("/api").json()
    assert body["console"] == "/app"


def test_the_root_url_opens_the_console_when_it_is_built(client):
    response = client.get("/", follow_redirects=False)
    if (DIST / "index.html").is_file():
        assert response.status_code in (307, 308)
        assert response.headers["location"] == "/app/"
    else:
        # No bundle: the front door is still the single-file dashboard.
        assert response.status_code == 200
        assert "LIVE TRADING DISABLED" in response.text


def test_the_console_alias_redirects(client):
    response = client.get("/console", follow_redirects=False)
    assert response.status_code in (307, 308)
    assert response.headers["location"] == "/app/"


def test_the_legacy_dashboard_stays_available(client):
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "LIVE TRADING DISABLED" in response.text
    # And it advertises the new console.
    assert 'href="/app/"' in response.text
