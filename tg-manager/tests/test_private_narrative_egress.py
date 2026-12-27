"""Narrative AI refusal is explicit and cannot schedule placeholder posts."""
import pytest

from services import ai_gateway, ai_providers, narrative_engine


@pytest.mark.asyncio
async def test_opaque_narrative_generation_cannot_reach_model(monkeypatch):
    calls = []
    async def complete(*args, **kwargs):
        calls.append("model")
        return None
    monkeypatch.setattr(ai_gateway, "complete", complete)
    with pytest.raises(RuntimeError, match="внешняя передача запрещена"):
        await narrative_engine.generate_campaign_posts("synthetic topic", "synthetic private note", 1, 1, object())
    assert calls == []


@pytest.mark.asyncio
async def test_auto_campaign_creation_refused_before_generation_or_storage(monkeypatch):
    calls = []
    async def generate(*args, **kwargs):
        calls.append("generate")
        return []
    monkeypatch.setattr(narrative_engine, "generate_campaign_posts", generate)
    class Pool:
        def acquire(self):
            calls.append("write")
            raise RuntimeError("storage not allowed")
    with pytest.raises(RuntimeError, match="внешняя передача запрещена"):
        await narrative_engine.create_campaign(Pool(), 7, "synthetic", "private", ["fixture"], 1, "trend", object())
    assert calls == []


@pytest.mark.asyncio
async def test_signed_narrative_create_returns_privacy_without_discovery(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_content
    from services.mini_app_auth import make_token
    key = "1:synthetic-private-narr"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    calls = []
    def discover():
        calls.append("providers")
        return []
    monkeypatch.setattr(ai_providers, "configured_providers", discover)
    class Pool:
        async def fetch(self, *args):
            calls.append("read")
            return [{"channel_id": 1, "acc_id": 1, "username": "fixture", "title": "fixture"}]
        async def fetchval(self, *args):
            calls.append("read")
            return 1
    async def create(*args, **kwargs):
        calls.append("create")
        return 1
    monkeypatch.setattr(narrative_engine, "create_campaign", create)
    app = web.Application()
    mini_app_content.setup_routes(app, Pool())
    path = "/api/miniapp/narrative"
    auth = {"Authorization": "Bearer " + make_token(123, key)}
    body = {"topic": "synthetic", "core_message": "private fixture", "channel_ids": [1]}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post(path, json=body)).status == 401
        response = await client.post(path, headers=auth, json=body)
        assert response.status == 409
        error = (await response.json())["error"]
        assert "внешняя передача запрещена" in error and "private fixture" not in error
    assert calls == []


@pytest.mark.asyncio
async def test_bot_preview_and_stale_launch_do_not_access_fsm_or_provider(monkeypatch):
    from bot.handlers import narrative_hub
    from types import SimpleNamespace
    calls = []
    async def answer(callback, *args, **kwargs):
        return None
    async def edit(callback, text, markup):
        calls.append(text)
    def forbidden(*args, **kwargs):
        raise AssertionError("must refuse without state/provider access")
    class State:
        def __getattr__(self, name):
            return forbidden
    monkeypatch.setattr(narrative_hub, "safe_answer", answer)
    monkeypatch.setattr(narrative_hub, "_edit", edit)
    monkeypatch.setattr(ai_providers, "configured_providers", forbidden)
    callback = SimpleNamespace(from_user=SimpleNamespace(id=7))
    await narrative_hub.cb_narr_create(callback, State())
    await narrative_hub.cb_narr_set_spread(callback, SimpleNamespace(action="set_spread_4"), State(), object())
    await narrative_hub.cb_narr_launch(callback, State(), object())
    class Message:
        @property
        def text(self):
            raise AssertionError("do not inspect stale private input")
        async def answer(self, text):
            calls.append(text)
    await narrative_hub.msg_narr_topic(Message(), State())
    await narrative_hub.msg_narr_core(Message(), State(), object())
    assert len(calls) == 5 and all("внешняя передача запрещена" in c for c in calls)


@pytest.mark.asyncio
async def test_legacy_direct_generation_refuses_without_gateway(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("no provider or model access")
    monkeypatch.setattr(ai_gateway, "complete", forbidden)
    with pytest.raises(narrative_engine.PrivateNarrativeInferenceUnavailable):
        await narrative_engine._call_ai("private fixture", object())


def test_mobile_stale_draft_is_not_posted(tmp_path):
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
    result = subprocess.run(["node", "deploy/scripts/check_private_narrative_dom.mjs", str(target)],
                            cwd=root, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
