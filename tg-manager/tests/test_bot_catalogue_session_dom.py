"""Production-lazy mobile bot catalogue, with a fixture-only HTTP transport."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.parametrize("case", ["search keeps the in-flight bot page",
                                  "discovered bot management follows its exact visible origin",
                                  "bot funnel screen rejects stale data and controls"])
def test_bot_catalogue_keeps_loading_status_on_local_search(case):
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", f"--test-name-pattern={case}",
         "deploy/scripts/check_bot_catalogue_session_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
