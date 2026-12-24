"""Регресс (PRODUCT_DEPTH_PLAN P1): владелец бота видит статус AI.

Было: «Статус AI» только у админа (admin._adm_ai_status); у владельца бота при
сбое ИИ-автоответчика — тишина (ошибка только в лог). Добавлены owner-scoped
`GET /api/miniapp/ai/status` (какие провайдеры настроены) и
`POST /api/miniapp/ai/test` (live-пинг, реюз ai_providers.ping_providers) + блок
«Статус AI» на экране авто-ответов.
"""
from __future__ import annotations

import inspect
import os
import re

from services import ai_providers, mini_app_api
from tests.miniapp_source import api_source
from tests.miniapp_source import miniapp_source

_HTML = os.path.join(os.path.dirname(__file__), "..", "mini_app", "index.html")


def test_ping_providers_helper_exists_and_shape():
    assert hasattr(ai_providers, "ping_providers"), "нужен общий хелпер ping_providers"
    src = inspect.getsource(ai_providers.ping_providers)
    assert "configured_providers()" in src, "ping_providers должен реюзать configured_providers"
    assert '"ok"' in src and '"ms"' in src and '"name"' in src, "shape [{name,ok,ms}]"
    # не бросает — сбои инкапсулированы в ok=False
    assert "except Exception" in src


def test_owner_endpoints_registered_and_scoped():
    src = api_source()
    assert re.search(r'add_get\(\s*"/api/miniapp/ai/status"\s*,\s*ai_status', src)
    assert re.search(r'add_post\(\s*"/api/miniapp/ai/test"\s*,\s*ai_test', src)
    for handler in ("ai_status", "ai_test"):
        m = re.search(rf"async def {handler}\(.*?\n(.*?)\n    async def ", src, re.DOTALL)
        assert m, f"handler {handler} not found"
        body = m.group(1)
        assert "_get_uid(request)" in body and "Unauthorized" in body, (
            f"{handler} должен быть owner-scoped (требовать uid)"
        )
    # Availability is not implied by externally configured credentials.
    m = re.search(r"async def ai_status\(.*?\n(.*?)\n    async def ", src, re.DOTALL)
    assert "configured_providers" not in m.group(1)
    assert '"inference_available": False' in m.group(1)
    m = re.search(r"async def ai_test\(.*?\n(.*?)\n    async def ", src, re.DOTALL)
    assert "ping_providers" in m.group(1) and "_is_admin(uid)" in m.group(1)


def test_ui_ai_status_block_wired():
    html = miniapp_source()
    assert 'id="aiStatusBox"' in html, "нет контейнера статуса AI на экране авто-ответов"
    for fn in ("function loadAiStatus", "async function testAi"):
        assert fn in html, f"нет JS {fn}"
    # экран авто-ответов подгружает статус AI при открытии
    m = re.search(r"async function openArScreen\(\)\s*\{(.*?)\n\}", html, re.DOTALL)
    assert m and "loadAiStatus()" in m.group(1), "openArScreen должен вызывать loadAiStatus()"
    # вызовы идут на owner-эндпоинты
    assert "'/api/miniapp/ai/status'" in html and "'/api/miniapp/ai/test'" in html


async def test_signed_status_refuses_even_when_admin_connectivity_works(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import ai_gateway, ai_claude, owner_sessions
    from services.mini_app_auth import make_token

    key = "100001:synthetic-signature-key-for-ai-status"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    monkeypatch.setattr(owner_sessions, "_REVOKED", {"ended"})
    monkeypatch.setattr(mini_app_api, "_is_admin", lambda uid: uid == 72)

    def forbidden(*args, **kwargs):
        raise AssertionError("no provider discovery for inference")
    monkeypatch.setattr(ai_providers, "configured_providers", forbidden)
    monkeypatch.setattr(ai_claude, "enabled", forbidden)
    calls = []
    async def ping():
        calls.append("fixed transport diagnostic")
        return [{"name": "synthetic", "ok": True, "ms": 1}]
    monkeypatch.setattr(ai_providers, "ping_providers", ping)

    class Pool:
        async def fetch(self, *args): return []
        async def fetchrow(self, *args): return None
        async def fetchval(self, *args): return None
        async def execute(self, *args): return "OK"

    from services.contacts_hub import legacy_crm
    async def no_backfill(pool):
        return None
    monkeypatch.setattr(legacy_crm, "run_backfill_once", no_backfill)
    app = web.Application()
    mini_app_api.setup_routes(app, Pool())
    def auth(uid, sid="privacy-test"):
        return {"Authorization": "Bearer " + make_token(uid, key, sid=sid)}
    async with TestClient(TestServer(app)) as client:
        for method, suffix in [("GET", "status"), ("POST", "test")]:
            path = "/api/miniapp/ai/" + suffix
            for token, expected in [({}, 401), (auth(71, "ended"), 403)]:
                response = await client.request(method, path, headers=token)
                assert response.status == expected
            for uid in (71, 72):
                response = await client.request(method, path, headers=auth(uid))
                assert response.status == 200
                data = await response.json()
                assert data["inference_available"] is False and data["privacy_blocked"]
                assert data["hint"] == ai_gateway.PRIVACY_MESSAGE
                if suffix == "status":
                    assert not data["configured"] and not data["providers"]
                else:
                    assert not data["any_ok"] and data["transport_only"]
                    assert bool(data["providers"]) is (uid == 72)
        assert calls == ["fixed transport diagnostic"]


def test_privacy_status_in_production_lazy_mobile(tmp_path):
    import shutil
    import subprocess
    from pathlib import Path
    import pytest
    from services import miniapp_lazy
    if not (shutil.which("node") and os.getenv("CHROME_BIN")):
        pytest.skip("Chromium needed")
    root = Path(__file__).resolve().parents[1]
    target = tmp_path / "app"
    miniapp_lazy.build_dir(str(root / "mini_app"), str(target))
    result = subprocess.run(["node", "deploy/scripts/check_private_ai_status_dom.mjs", str(target)],
                            cwd=root, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
