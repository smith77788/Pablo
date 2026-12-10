"""Подтверждение удаления в настоящем браузере, на изолированной lazy-сборке."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_template_delete_requires_named_confirmation():
    root = Path(__file__).resolve().parents[1]
    if not shutil.which("node"):
        pytest.skip("Для проверки нужен Node.js")
    result = subprocess.run(["node", "tests/lead_template_delete_browser.mjs"], cwd=root,
                            capture_output=True, text=True, timeout=90, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
