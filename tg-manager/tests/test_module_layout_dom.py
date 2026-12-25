"""Production-lazy personal page builder, no Telegram calls."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def test_production_composition_exposes_layout_read_and_save():
    # The UI builds the path dynamically, so static literal call scanning
    # cannot prove both HTTP methods. Check the composed app, without I/O.
    from services import payment_webhook
    from tests.miniapp_routes import StubPool

    app = payment_webhook.make_app(StubPool(), object(), role="all")
    methods = {
        route.method
        for route in app.router.routes()
        if route.resource and route.resource.get_info().get("formatter")
        == "/api/miniapp/module-layout/{module}"
    }
    assert methods == {"GET", "HEAD", "PUT"}


@pytest.mark.skipif(not os.environ.get("CHROME_BIN") or not shutil.which("node"), reason="requires Chromium and Node")
def test_module_layout_designer_in_mobile_miniapp():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "deploy/scripts/check_module_layout_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=110, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for width in (320, 390):
        assert f"OK {width} save" in result.stdout
        assert f"OK {width} conflict" in result.stdout
        assert f"OK {width} retired" in result.stdout
        assert f"OK {width} refused" in result.stdout
        assert f"OK {width} wrong-receipt" in result.stdout
        assert f"OK {width} audience" in result.stdout
        for scenario in ("focus-save", "focus-moved", "focus-refused", "focus-reset",
                         "audience-focus-keep", "audience-focus-moved",
                         "audience-focus-block", "audience-focus-reorder", "audience-focus-hidden",
                         "audience-recover-back", "audience-recover-proof",
                         "body-read-timeout", "body-write-timeout", "body-write-repeat",
                         "wrong-reset", "audience-wrong-reset", "audience-reset",
                         "unverified-proof", "audience-unverified-proof", "malformed-analytics"):
            assert f"OK {width} {scenario}" in result.stdout
