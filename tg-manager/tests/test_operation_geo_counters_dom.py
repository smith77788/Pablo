"""Read-only disclosure and session protection in the production-lazy Mini App."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tests.browser_env import browser_missing_reason


def test_operation_geo_counters_browser():
    reason = browser_missing_reason()
    if reason and not os.getenv("CI"):
        pytest.skip(reason)
    result = subprocess.run(
        ["node", "--test", "deploy/scripts/check_operation_geo_counters_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        text=True, capture_output=True, check=False, timeout=65,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for width in (320, 390):
        assert f"{width}px: pending Geo counters are retired" in result.stdout
        assert f"{width}px: a disclosure from the previous proof admits no Geo read" in result.stdout
        assert f"{width}px: accepted same-proof token renewal" in result.stdout
