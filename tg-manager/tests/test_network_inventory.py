"""Guard the separately loaded local planning tool, not one more boot script."""
import gzip
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from services.miniapp_minify import strip_js
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parent.parent
ASSET = ROOT / "mini_app/network_inventory.js"


def test_inventory_is_on_demand_and_bounded():
    html = miniapp_source()
    assert 'onclick="loadNetworkInventory(this)"' in html
    assert "await import(new URL('network_inventory.js', document.baseURI)" in html
    assert not re.search(r"<(?:script|link)\b[^>]*network_inventory\.js", html)
    sw = (ASSET.parent / "sw.js").read_text(encoding="utf-8")
    assert ASSET.name not in sw
    source = ASSET.read_text(encoding="utf-8")
    assert len(gzip.compress(strip_js(source).encode(), 6)) < 4096
    assert ASSET.stat().st_size < 12 * 1024  # same-route fallback without compression
    assert not re.search(r"\b(?:fetch|api|XMLHttpRequest|WebSocket|localStorage|sessionStorage)\b", source)


def test_inventory_classifies_rows_without_network():
    if not shutil.which("node"):
        pytest.skip("Node.js is not available")
    subprocess.run(["node", "deploy/scripts/check_network_inventory.mjs"],
                   cwd=ROOT, check=True, timeout=15)
