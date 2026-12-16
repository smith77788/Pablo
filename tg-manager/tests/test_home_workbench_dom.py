"""Проверяет первый экран и раскрытие подробностей в штатной lazy-сборке."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.parametrize("scenario",[[],["--frequent"]],ids=["dashboard","shortcuts"])
def test_mobile_home_workbench_browser(scenario):
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_home_workbench_dom.mjs", *scenario],
        cwd=root,
        env={**os.environ,"PYTHON":sys.executable},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
