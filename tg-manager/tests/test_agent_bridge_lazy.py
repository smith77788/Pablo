"""Экран подключения ИИ не должен занимать бюджет первого открытия."""
from pathlib import Path

from services import miniapp_assets as ma, miniapp_gzip as gz, miniapp_lazy as lz, miniapp_minify as mm


def test_agent_bridge_open_is_deferred():
    root = Path(__file__).resolve().parents[1] / "mini_app"

    def read(rel):
        path = root / rel
        return path.read_text(encoding="utf-8") if path.is_file() else None

    html = mm.minify_html(read("index.html"))
    page = lz.split_page(html, read,
                         lambda text, _label: mm.strip_js(text), boot=lz.read_boot(str(root)))
    # Экраны интеграций живут в своих модулях screens/*.js, которые грузятся
    # только при открытии экрана. Функция обязана быть либо в таком модуле,
    # либо в ленивом куске страницы, но не в первом открытии.
    screens = {p.name: p.read_text(encoding="utf-8") for p in (root / "screens").glob("*.js")}
    for name in ("openAgentBridge", "openWebhook", "_igRenderWebhook"):
        assert name not in page.kept, page.kept.get(name)
        in_module = any(f"function {name}(" in text for text in screens.values())
        assert in_module or any(name in chunk.names for chunk in page.chunks), name
        assert f"function {name}(" not in page.html, name
    assert "/api/miniapp/agent-bridge/config" not in page.html
    # Реальный HTTP-путь наносит метки версий перед сжатием ленивой страницы.
    stamped = ma.stamp_versions(page.html, ma.versions_for(str(root), html))
    total = len(gz.compress(stamped.encode()))
    for rel, transform in (("telegram-web-app.js", mm.strip_js), ("ui_kit.css", mm.strip_css)):
        total += len(gz.compress(mm.safe(transform, read(rel), rel).encode(),
                                 static_js=rel.endswith(".js")))
    assert total < 205 * 1024, total


def test_integrations_read_paths_full_and_lazy_mobile():
    import json
    import os
    import subprocess
    import sys

    import pytest
    from tests.browser_env import browser_missing_reason

    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    root = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        ["node", "deploy/scripts/check_integrations_lazy_read_dom.mjs"], cwd=root,
        env={**os.environ, "PYTHON": sys.executable}, text=True,
        capture_output=True, timeout=180, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    receipts = [json.loads(line) for line in run.stdout.splitlines() if line.startswith("{")]
    assert {(r["mode"], r["width"]) for r in receipts} == {
        (mode, width) for mode in ("lazy", "full") for width in (320, 390)
    }
    assert all(r["staleBridge"] and r["staleWebhook"] and r["readFilter"] and r["zeroWrites"] for r in receipts)
