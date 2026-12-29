"""Настоящие HTTP-запросы адаптера, без моделей и внешней отправки аудио."""
import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mimvox
from services import mini_app_mimvox


def test_connection_configuration_fails_closed(monkeypatch):
    monkeypatch.setenv("MIMVOX_ENABLED", "true")
    monkeypatch.setenv("MIMVOX_API_TOKEN", "test-token")
    for url in ("http://remote.example", "https://u:p@voice.example", "https://voice.example/rpc",
                "https://voice.example?x=y", "https://voice.example:bad", "file:///tmp/voice"):
        monkeypatch.setenv("MIMVOX_BASE_URL", url)
        assert not mimvox.settings().base
    monkeypatch.setenv("MIMVOX_BASE_URL", "https://voice.example")
    monkeypatch.setenv("MIMVOX_VOICES_BY_OWNER", '["voice"]')
    assert not mimvox.settings().base


def test_authenticated_voice_workflow_and_isolation(monkeypatch):
    async def run():
        # Synthetic attestation and local fake server exercise the unchanged
        # authorized transport contract, not real model availability.
        monkeypatch.setattr(mimvox, "local_synthesis_available", lambda: True)
        from services import mini_app_api as api
        from services.mini_app_auth import make_token

        monkeypatch.setattr(api, "_bot_token", lambda: "123456:mimvox-test-secret")
        monkeypatch.setenv("MIMVOX_ENABLED", "true")
        monkeypatch.setenv("MIMVOX_API_TOKEN", "provider-secret")
        monkeypatch.setattr(mimvox, "MAX_AUDIO", 32)
        monkeypatch.setenv("MIMVOX_VOICES_BY_OWNER", json.dumps({"701": ["own-voice"]}))
        calls = []
        mode = {"value": "ok"}

        async def upstream(request):
            assert request.headers["Authorization"] == "Bearer provider-secret"
            calls.append(request.path)
            if request.path == "/health":
                return web.json_response({"status": "ok", "engine": {"models": {
                    "tts": "ready" if mode["value"] != "missing" else "missing"}}})
            if request.path == "/v1/audio/voices":
                return web.json_response({"voices": [
                    {"id": "own-voice", "name": "Мой голос", "language": "ru"},
                    {"id": "other-voice", "name": "ЧУЖОЕ ИМЯ", "language": "en"}]})
            assert request.path == "/v1/audio/speech"
            data = await request.json()
            assert data == {"model": "mimvox", "input": "Привет", "voice": "own-voice",
                            "response_format": "mp3", "language": "ru"}
            if mode["value"] == "redirect":
                return web.Response(status=302, headers={"Location": "/private"})
            if mode["value"] == "secret":
                return web.Response(status=500, text="provider-secret /private/path")
            if mode["value"] == "wrong":
                return web.json_response({"not": "audio"})
            if mode["value"] == "oversize":
                return web.Response(body=b"x" * 33, content_type="audio/mpeg")
            return web.Response(body=b"ID3-test-audio", content_type="audio/mpeg")

        remote = web.Application()
        remote.router.add_route("*", "/{tail:.*}", upstream)
        async with TestServer(remote) as server:
            monkeypatch.setenv("MIMVOX_BASE_URL", str(server.make_url("/")))
            app = web.Application()
            mini_app_mimvox.setup_routes(app, None)
            async with TestClient(TestServer(app)) as client:
                auth = {"Authorization": "Bearer " + make_token(701, api._bot_token())}
                other = {"Authorization": "Bearer " + make_token(702, api._bot_token())}
                path = "/api/miniapp/mimvox"
                assert (await client.get(path)).status == 401
                assert (await client.post(path + "/speech", json={})).status == 401
                assert not calls
                response = await client.get(path, headers=other)
                assert (await response.json())["voices"] == []
                assert not calls
                response = await client.get(path, headers=auth)
                data = await response.json()
                assert data["ready"] is True
                assert data["voices"] == [{"id": "own-voice", "name": "Мой голос", "language": "ru"}]
                assert "provider-secret" not in str(data) and "ЧУЖОЕ" not in str(data)
                payload = {"text": "Привет", "voice": "own-voice", "language": "ru", "consent": True}
                for change in ({"voice": "other-voice"}, {"consent": False}, {"text": ""},
                               {"text": "я" * 4097}, {"format": "../../private"}, {"language": []}):
                    before = len(calls)
                    response = await client.post(path + "/speech", json={**payload, **change}, headers=auth)
                    assert response.status == 400
                    assert len(calls) == before
                assert (await client.post(path + "/speech", json=payload, headers=other)).status == 400
                response = await client.post(path + "/speech", json=payload, headers=auth)
                assert response.status == 200
                assert await response.read() == b"ID3-test-audio"
                assert response.headers["Cache-Control"] == "private, no-store"
                for value in ("redirect", "secret", "wrong", "oversize"):
                    mode["value"] = value
                    before = len(calls)
                    response = await client.post(path + "/speech", json=payload, headers=auth)
                    assert response.status == 502
                    assert "provider-secret" not in await response.text()
                    assert len(calls) == before + 1  # Нет повтора или перехода на другой URL.
                mode["value"] = "missing"
                assert not (await (await client.get(path, headers=auth)).json())["ready"]
                before = len(calls)
                monkeypatch.setenv("MIMVOX_ENABLED", "false")
                assert not (await (await client.get(path, headers=auth)).json())["enabled"]
                for invalid in ({}, {**payload, "voice": []}, {**payload, "format": "raw"},
                                {**payload, "consent": False}, {**payload, "text": 123},
                                {**payload, "language": []}, {**payload, "voice": ""}):
                    assert (await client.post(path + "/speech", json=invalid, headers=auth)).status == 400
                assert (await client.post(path + "/speech", json=payload, headers=auth)).status == 503
                assert len(calls) == before
                monkeypatch.setenv("MIMVOX_ENABLED", "true")
                monkeypatch.delenv("MIMVOX_BASE_URL")
                assert (await client.post(path + "/speech", json={}, headers=auth)).status == 400
                assert (await client.post(path + "/speech", json=payload, headers=auth)).status == 503
                assert len(calls) == before

    asyncio.run(run())


def test_busy_generator_does_not_queue(monkeypatch):
    async def run():
        # Test-only positive attestation; the locked generator must not contact it.
        monkeypatch.setattr(mimvox, "local_synthesis_available", lambda: True)
        monkeypatch.setenv("MIMVOX_BASE_URL", "https://voice.example")
        monkeypatch.setenv("MIMVOX_ENABLED", "true")
        monkeypatch.setenv("MIMVOX_API_TOKEN", "test-token")
        monkeypatch.setenv("MIMVOX_VOICES_BY_OWNER", '{"701":["own-voice"]}')
        client = mimvox.Client()
        async with client._generating:
            with pytest.raises(mimvox.MimvoxError, match="уже выполняется") as error:
                await client.speech(701, {"text": "Привет", "voice": "own-voice", "consent": True})
            assert error.value.status == 409
    asyncio.run(run())


def test_cold_speech_survives_general_middleware_budget(monkeypatch):
    async def run():
        from services import mini_app_api as api
        observed = []
        wait_for = asyncio.wait_for

        async def bounded_wait(task, timeout):
            observed.append(timeout)
            return await wait_for(task, timeout)

        monkeypatch.setattr(api.asyncio, "wait_for", bounded_wait)

        async def slow(request):
            await asyncio.sleep(0.04)
            return web.Response(text="готово")

        app = web.Application(middlewares=[api.make_request_timeout_middleware(0.01)])
        app.router.add_post("/api/miniapp/mimvox/speech", slow)
        app.router.add_post("/api/miniapp/other", slow)
        async with TestClient(TestServer(app)) as client:
            assert (await client.post("/api/miniapp/mimvox/speech")).status == 200
            assert (await client.post("/api/miniapp/other")).status == 504
        assert 180 < observed[0] <= 190
        assert observed[1] == 0.01
    asyncio.run(run())
