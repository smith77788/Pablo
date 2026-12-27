"""Реальный production-lazy Mini App: приватные отчёты не пересекают границу сеанса."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_sales_growth_read_scope_on_mobile():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    app = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_sales_growth_read_scope_dom.mjs"],
        cwd=app, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=100, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
