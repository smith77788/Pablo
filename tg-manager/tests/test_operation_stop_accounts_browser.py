"""Exercise stop-account consent in the production lazy Mini App."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_stop_accounts_consent_is_bound_to_its_card_and_session():
    node, chrome = shutil.which("node"), os.environ.get("CHROME_BIN") or shutil.which("chromium")
    playwright = os.environ.get("PLAYWRIGHT_JS")
    if not (node and chrome and playwright):
        if os.environ.get("CI"):
            pytest.fail("Chromium, Node and Playwright are required for stop-account checks")
        pytest.skip("Chromium and Playwright are required for the local browser test")
    env = {**os.environ, "CHROME_BIN": chrome, "PLAYWRIGHT_JS": playwright}
    env.pop("WIDTHS", None)
    env.pop("CASES", None)
    run = subprocess.run(
        [node, "deploy/scripts/check_operation_stop_accounts_dom.mjs"], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=150, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    cases = [line for line in run.stdout.splitlines() if line.startswith("OK ")]
    assert len(cases) == len(set(cases)) == 32
    assert {f"OK {w} {name}" for w in (320, 390) for name in ("old-card", "boot", "late-error", "pin")} <= set(cases)
