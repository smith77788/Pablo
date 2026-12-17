"""Exercise native confirmation from exact bot cards in the production-lazy UI."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_bot_card_mutations_keep_their_confirmed_origin():
    if not shutil.which("node") or not all(
        Path(os.getenv(key, "")).is_file() for key in ("PLAYWRIGHT_JS", "CHROME_BIN")
    ):
        pytest.skip("requires Node.js, PLAYWRIGHT_JS and CHROME_BIN")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        # Только свои подтесты: весь файл проверок карточки бота вырос в
        # несколько раз и целиком гоняется в test_account_bots_verified_postgres.
        ["node", "--test",
         "--test-name-pattern=native bot confirmation cannot outlive its origin",
         str(root / "deploy/scripts/check_bot_card_identity_dom.mjs")],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for width in (320, 390):
        assert f"{width}px: native bot confirmation cannot outlive its origin" in result.stdout
