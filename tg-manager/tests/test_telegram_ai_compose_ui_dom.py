"""Real mobile full/lazy private-compose UI, synthetic requests only."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize('width', ['320', '390'])
@pytest.mark.parametrize('full', ['0', '1'])
def test_private_draft_does_not_reach_compose_api(width, full):
    if not shutil.which('node') or not os.getenv('CHROME_BIN'):
        pytest.skip('нужен локальный Chromium')
    result = subprocess.run(
        ['node', 'deploy/scripts/check_accounts_navigation.mjs'],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, 'PYTHON': os.sys.executable, 'ACCOUNTS_FULL': full,
             'ACCOUNTS_AI_ONLY': '1', 'ACCOUNTS_MOBILE_WIDTH': width},
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
