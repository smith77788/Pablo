"""Opaque image inputs are never sent to an external model."""
from unittest.mock import AsyncMock, Mock

import pytest
from services import ai_claude, ai_providers, va_image, va_media

PRIVATE = "SYNTHETIC_PRIVATE_IMAGERY_INPUT"


@pytest.mark.asyncio
async def test_illustration_decision_does_not_send_post_or_pillar(monkeypatch):
    call = AsyncMock(return_value='{"need":true,"prompt":"synthetic"}')
    monkeypatch.setattr(ai_claude, "complete", call)
    assert await va_image.decide_illustration(PRIVATE, PRIVATE) == (False, "")
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_image_generation_does_not_discover_providers_or_send_prompt(monkeypatch):
    from types import SimpleNamespace
    import aiohttp
    discovery = Mock(return_value=[SimpleNamespace(name="openai", api_key="fixture",
                                                      base_url="https://fixture.invalid")])
    session = Mock(side_effect=AssertionError("HTTP forbidden"))
    monkeypatch.setattr(ai_providers, "configured_providers", discovery)
    monkeypatch.setattr(aiohttp, "ClientSession", session)
    assert va_image.image_generation_available() is False
    assert await va_image.generate_image_bytes(PRIVATE) is None
    discovery.assert_not_called()
    session.assert_not_called()


def test_required_image_refusal_is_not_success_or_text_only():
    failure = va_media.require_download({"require_media": True, "media_prompt": PRIVATE}, None)
    assert failure["status"] == "failed" and "конфиденциальност" in failure["summary"].lower()
    assert PRIVATE not in failure["summary"]
    # Already approved local media and optional media retain their own semantics.
    assert va_media.require_download({"require_media": True}, b"fixture") is None
    assert va_media.require_download({"media_prompt": PRIVATE}, None) is None
    assert "одобренное изображение" in va_media.require_download({"require_media": True}, None)["summary"]


@pytest.mark.asyncio
@pytest.mark.parametrize("required", [False, True])
async def test_signed_image_request_is_refused_before_queue(monkeypatch, required):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, operation_bus
    from services.mini_app_auth import make_token

    token = "1:synthetic-image-privacy"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    class Pool:
        async def fetchval(self, *args, **kwargs):
            return 1

        async def fetch(self, *args, **kwargs):
            return []

        async def fetchrow(self, *args, **kwargs):
            return None

        async def execute(self, *args, **kwargs):
            return "OK"

    pool = Pool()
    submit = AsyncMock(side_effect=AssertionError("must not enqueue image request"))
    monkeypatch.setattr(operation_bus, "submit", submit)
    discovery = Mock(side_effect=AssertionError("must not discover external provider"))
    monkeypatch.setattr(ai_providers, "configured_providers", discovery)
    app = web.Application()
    mini_app_api.setup_routes(app, pool)
    path = "/api/miniapp/mass_publish"
    auth = {"Authorization": "Bearer " + make_token(123, token)}
    body = {"text": "synthetic draft", "media_prompt": PRIVATE, "require_media": required}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post(path, json=body)).status == 401
        response = await client.post(path, headers=auth, json=body)
        assert response.status == 400
        message = (await response.json())["error"]
        assert "конфиденциальност" in message.lower() and PRIVATE not in message
        target = await client.get(path + "/targets", headers=auth)
        assert target.status == 200 and (await target.json())["ai_image"] is False
    submit.assert_not_awaited()
    discovery.assert_not_called()


def test_stale_image_choice_is_not_silently_dropped_in_miniapp(tmp_path):
    import os
    import shutil
    import subprocess
    from pathlib import Path
    from services import miniapp_lazy

    if not (shutil.which("node") and os.getenv("CHROME_BIN")):
        pytest.skip("Chromium needed")
    root = Path(__file__).resolve().parents[1]
    target = tmp_path / "app"
    miniapp_lazy.build_dir(str(root / "mini_app"), str(target))
    result = subprocess.run(["node", "deploy/scripts/check_private_image_dom.mjs", str(target)],
                            cwd=root, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
