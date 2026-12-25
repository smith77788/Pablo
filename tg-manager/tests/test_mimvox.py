"""Настоящие HTTP-запросы адаптера, без моделей и внешней отправки аудио."""
import asyncio

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mimvox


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
