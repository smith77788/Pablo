"""JS-контракты новых интеграций реально исполняются в CI через pytest."""
import subprocess
from pathlib import Path


def test_contact_agent_javascript_behaviour():
    root = Path(__file__).resolve().parents[1]
    subprocess.run(['node', 'tests/test_contact_agent_js.cjs'], cwd=root,
                   check=True, capture_output=True, text=True, timeout=30)
