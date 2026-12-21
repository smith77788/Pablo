"""Exercise the shipped lazy CRM card without Telegram or an AI provider."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_next_step_clipboard_continuation_is_owned_by_its_card():
    node, chrome = shutil.which("node"), os.environ.get("CHROME_BIN") or shutil.which("chromium")
    playwright = os.environ.get("PLAYWRIGHT_JS")
    if not (node and chrome and playwright):
        if os.environ.get("CI"):
            pytest.fail("Chromium, Node and Playwright are required for CRM continuation checks in CI")
        pytest.skip("Chromium and Playwright are required for the local browser test")
    env = {**os.environ, "CHROME_BIN": chrome, "PLAYWRIGHT_JS": playwright}
    env.pop("WIDTHS", None)
    env.pop("CASES", None)
    out = subprocess.run(
        [node, "deploy/scripts/check_crm_next_scope.mjs"], cwd=ROOT, env=env,
        text=True, timeout=160, capture_output=True, check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert sum(line.startswith("OK ") for line in out.stdout.splitlines()) == 18
