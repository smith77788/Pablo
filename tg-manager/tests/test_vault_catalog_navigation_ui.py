"""The existing owner-scoped Vault is discoverable through the real mobile catalogue."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_vault_catalog_and_drawer_on_production_lazy_build():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    result = subprocess.run(
        ["node", "deploy/scripts/check_vault_catalog_navigation.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
