"""PWA assets: installable, and unable to cache account data.

The security assertion is the important one. A trading console cached on a phone
is a data leak, and a stale balance rendered as current is worse than none, so
``sw.js`` is checked for the paths it must never touch.
"""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PUBLIC = ROOT / "frontend" / "public"
MANIFEST = PUBLIC / "manifest.webmanifest"
WORKER = PUBLIC / "sw.js"
OFFLINE = PUBLIC / "offline.html"
INDEX = ROOT / "frontend" / "index.html"
ENTRY = ROOT / "frontend" / "src" / "main.jsx"


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads(MANIFEST.read_text())


def test_the_manifest_is_valid_json_with_the_required_fields(manifest):
    for field in ("name", "short_name", "start_url", "scope", "display", "icons"):
        assert manifest.get(field), f"manifest is missing {field}"
    assert manifest["display"] in ("standalone", "fullscreen", "minimal-ui")
    assert manifest["start_url"].startswith("/app")


def test_the_manifest_is_scoped_to_the_console_not_the_api(manifest):
    """A service worker scoped at / would put itself in front of the trading API."""

    assert manifest["scope"] == "/app/"
    assert manifest["start_url"] == "/app/"


def test_every_declared_icon_exists_and_is_a_real_png(manifest):
    for icon in manifest["icons"]:
        path = PUBLIC / Path(icon["src"]).name
        assert path.is_file(), f"missing icon file for {icon['src']}"
        raw = path.read_bytes()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} is not a PNG"
        width, height = struct.unpack(">II", raw[16:24])
        expected = icon["sizes"].split("x")
        assert [str(width), str(height)] == expected, f"{path.name} is {width}x{height}"


def test_a_maskable_icon_is_provided(manifest):
    """Android crops the icon to a circle; a non-maskable one gets its edges cut."""

    purposes = {icon.get("purpose", "any") for icon in manifest["icons"]}
    assert "maskable" in purposes


def test_the_worker_never_caches_api_or_health_paths():
    code = WORKER.read_text()

    assert "PRIVATE_PREFIXES" in code
    for path in ("/api/", "/metrics", "/health", "/livez", "/ready"):
        assert f"'{path}'" in code, f"the worker does not guard {path}"


def test_the_worker_refuses_requests_carrying_credentials():
    code = WORKER.read_text()

    assert "authorization" in code.lower()
    assert "x-api-key" in code.lower()
    assert "hasCredentials" in code


def test_the_worker_ignores_non_get_requests():
    code = WORKER.read_text()

    assert "request.method !== 'GET'" in code


def test_the_worker_only_precaches_the_shell_and_the_offline_page():
    """A worker that precaches the app can serve a stale balance after a restart."""

    code = WORKER.read_text()
    precache = re.search(r"cache\.addAll\(\[(.*?)\]\)", code, re.S)

    assert precache is not None
    assert "/api" not in precache.group(1)


def test_an_offline_page_exists_and_says_engines_run_on_the_server():
    text = OFFLINE.read_text()

    assert "offline" in text.lower()
    assert "run on the server" in text or "engines run on the server" in text
    assert "never" in text.lower()


def test_the_document_links_the_manifest_and_a_theme_colour():
    html = INDEX.read_text()

    assert 'rel="manifest"' in html
    assert "/app/manifest.webmanifest" in html
    assert 'name="theme-color"' in html
    assert 'rel="apple-touch-icon"' in html


def test_the_worker_is_registered_only_in_a_production_build():
    """In development a cached module graph looks like a code change that did not apply."""

    entry = ENTRY.read_text()

    assert "import.meta.env.PROD" in entry
    assert "serviceWorker" in entry
    assert "/app/sw.js" in entry


# --- the shortcuts have to open a page that exists -----------------------
APP = ROOT / "frontend" / "src" / "App.jsx"


def nav_page_ids() -> list[str]:
    """The console's pages, in sidebar order, read from ``NAV_ITEMS``."""

    source = APP.read_text()
    block = re.search(r"const NAV_ITEMS = \[(.*?)\n\];", source, re.S)
    assert block is not None, "NAV_ITEMS not found in App.jsx"
    return re.findall(r"id: '([^']+)'", block.group(1))


def test_every_shortcut_opens_a_page_the_console_implements(manifest):
    """A shortcut advertising a route the console cannot open lands on the home page.

    That is silent rather than broken-looking, which is worse: the operator asked
    for Risk and got Overview. ``#risk`` was exactly this before hash navigation
    existed.
    """

    pages = set(nav_page_ids())
    assert pages, "no pages found in NAV_ITEMS"

    for shortcut in manifest.get("shortcuts", []):
        url = shortcut["url"]
        assert url.startswith("/app/"), url
        fragment = url.split("#", 1)[1] if "#" in url else ""
        if not fragment:
            # No fragment means the home page, which by definition exists.
            continue
        assert fragment in pages, (
            f"shortcut {shortcut['name']!r} points at #{fragment}, "
            f"which is not one of {sorted(pages)}"
        )


def test_the_console_home_is_the_first_sidebar_entry():
    """The home page and the top of the sidebar are the same page, by construction."""

    source = APP.read_text()

    assert "const DEFAULT_PAGE = NAV_ITEMS[0].id;" in source
    assert "useState(pageFromHash)" in source, "the opening page must honour the URL hash"
    pages = nav_page_ids()
    assert pages[0] == "overview", f"sidebar starts with {pages[0]!r}"


def test_the_bare_install_url_is_the_home_page(manifest):
    """Opening the installed app must not deep-link somewhere the operator did not ask for."""

    assert manifest["start_url"] == "/app/"
    home = next(
        (item for item in manifest.get("shortcuts", []) if item["url"] == manifest["start_url"]),
        None,
    )
    assert home is not None, "no shortcut opens the install URL, so its label is a guess"
    assert home["name"].lower() == "overview"

