"""The read-only warning describes the real selection scope, not a launch."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("node") or not os.getenv("CHROME_BIN"), reason="нужен Chromium")
def test_bot_factory_reports_a_partial_or_unconfirmed_account_page():
    result = subprocess.run(
        ["node", "deploy/scripts/check_bot_factory_partial_accounts_dom.mjs"],
        cwd=ROOT, text=True, capture_output=True, timeout=80, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for width in (320, 390):
        assert f"{width}px: неполный список виден; запрос и выбор не расширены · 0 записей" in result.stdout
