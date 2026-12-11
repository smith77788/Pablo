"""Keep private note responses attached to the correct Mini App editor."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_bot_note_late_write_keeps_the_current_editor_in_chromium():
    if not shutil.which("node"):
        pytest.skip("browser check requires Node.js")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_bot_note_scope_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
