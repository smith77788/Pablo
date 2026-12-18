"""Test the actual Mini App selection helper with no external writes."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_curator_selection_uses_exact_reviewed_ids_and_scope():
    if not shutil.which("node"):
        pytest.skip("Node is required")
    project = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "deploy/scripts/check_curator_selection.mjs"],
        cwd=project, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('script', ['journal_scope', 'single_action'])
def test_curator_scope_in_lazy_mobile_ui(script):
    import os
    import sys

    if not shutil.which("node") or not all(
        Path(os.getenv(key, "")).is_file() for key in ("PLAYWRIGHT_JS", "CHROME_BIN")
    ):
        pytest.skip("requires Node.js, PLAYWRIGHT_JS and CHROME_BIN")
    result = subprocess.run(
        ["node", f"deploy/scripts/check_curator_{script}_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1], env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=55, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
