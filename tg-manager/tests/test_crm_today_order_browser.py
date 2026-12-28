"""Exercise CRM Today through its production-lazy deep link."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_crm_today_ignores_stale_open_reads():
    node, chrome = shutil.which("node"), os.environ.get("CHROME_BIN") or shutil.which("chromium")
    playwright = os.environ.get("PLAYWRIGHT_JS")
    if not (node and chrome and playwright):
        if os.environ.get("CI"):
            pytest.fail("Chromium, Node and Playwright are required for CRM Today checks in CI")
        pytest.skip("Chromium and Playwright are required for the local browser test")
    env = {**os.environ, "CHROME_BIN": chrome, "PLAYWRIGHT_JS": playwright}
    out = subprocess.run(
        [node, "--test", "--test-reporter=tap", "deploy/scripts/check_crm_today_order.mjs"],
        cwd=ROOT, env=env, text=True, timeout=170, capture_output=True, check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert "# pass 10" in out.stdout.splitlines()
