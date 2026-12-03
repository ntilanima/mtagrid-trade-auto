"""Static checks for the dashboard's inline JavaScript.

The dashboard is a single dependency-free HTML page, so its script block has no
build step: a syntax error there is only discovered in the browser, where it
silently leaves every panel at its placeholder ("DATA: —", "Loading…") because
*none* of the inline script runs.

That happened once: a templating pass rewrote two template literals into
``\\`...("" + modeName + "")...\\``` , which is not valid JavaScript, and the page
rendered as an empty skeleton with no console-visible failure in the API tests.

These checks fail fast instead:

1. no literal backslash-backtick mangling,
2. balanced template-literal backticks,
3. ``node --check`` parses the block when Node.js is available.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

DASHBOARD = Path(__file__).resolve().parent.parent / "dashboard" / "index.html"
NODE = shutil.which("node") or shutil.which("nodejs")

_INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S)


def inline_scripts() -> list[str]:
    assert DASHBOARD.is_file(), f"dashboard missing at {DASHBOARD}"
    return _INLINE_SCRIPT.findall(DASHBOARD.read_text(encoding="utf-8"))


def test_the_dashboard_has_a_non_empty_inline_script():
    scripts = inline_scripts()

    assert scripts, "the dashboard must keep its inline script"
    assert len(scripts) == 1
    assert len(scripts[0]) > 5000, "inline script looks truncated"


def test_inline_script_has_no_mangled_template_literals():
    for index, script in enumerate(inline_scripts()):
        bad_escape = script.count("\\`")
        assert bad_escape == 0, (
            f"script {index} contains {bad_escape} backslash-escaped backtick(s); "
            "that is invalid JavaScript and stops the whole dashboard from running"
        )
        assert '("" + ' not in script, (
            f"script {index} contains a string-concatenation remnant inside a "
            "template literal; use ${...} interpolation instead"
        )


def test_inline_script_has_balanced_template_literals():
    for index, script in enumerate(inline_scripts()):
        assert script.count("`") % 2 == 0, (
            f"script {index} has an odd number of backticks, so a template "
            "literal is unterminated"
        )


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed; JS parse check skipped")
def test_inline_script_parses(tmp_path):
    source = tmp_path / "dashboard_inline.js"
    source.write_text(inline_scripts()[0], encoding="utf-8")

    result = subprocess.run(
        [NODE, "--check", str(source)],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, (
        "the dashboard inline script does not parse, so no panel can ever load:\n"
        f"{result.stderr.strip()[:800]}"
    )
