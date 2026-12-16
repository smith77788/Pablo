"""Real Chromium UI checks at phone widths, external actions mocked."""
from pathlib import Path
import shutil
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_community_archive_and_existing_editor_browser():
    result = subprocess.run(["node", str(ROOT / "tests/community_archive_browser.mjs")],
                            cwd=ROOT, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
