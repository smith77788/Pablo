"""A tap must never remove a saved lead reply without naming and confirming it."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="browser check requires Node.js")
def test_lead_template_confirmation_names_and_guards_exact_target():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_lead_template_confirm_dom.mjs"],
        cwd=root, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
