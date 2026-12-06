"""Run the registered plan routes without reaching Telegram or PostgreSQL."""
from unittest.mock import AsyncMock
from uuid import UUID

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services import channel_description_intents, mini_app_api, mini_app_channels

_PLAN_ID = UUID("6e35614e-b236-425f-8d27-cb7399fda525")
_CREATE = "/api/miniapp/channels/description_plan"
_SAVE = f"{_CREATE}/{_PLAN_ID}/save"


@pytest.mark.asyncio
async def test_channel_description_plan_distinguishes_bad_input_and_internal_failure(monkeypatch):
    pool = object()
    create = AsyncMock(return_value={"ok": True})
    save = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: 831012)
    monkeypatch.setattr(channel_description_intents, "new_plan", create)
    monkeypatch.setattr(channel_description_intents, "save_stage", save)
    app = web.Application()
    mini_app_channels.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        for path in (_CREATE, _SAVE):
            for payload in (b'{"unfinished":', b'{"invalid":"\xff"}'):
                async with client.post(path, data=payload, headers={"Content-Type": "application/json"}) as reply:
                    assert reply.status == 400
                    assert "Не удалось прочитать" in (await reply.json())["error"]
        for value in ("0", "9223372036854775808", "-9223372036854775809"):
            async with client.post(_CREATE, json={"channel_ids": [value], "value": "Описание"}) as reply:
                assert reply.status == 400
        create.assert_not_awaited()
        save.assert_not_awaited()

        async with client.post(_CREATE, json={"channel_ids": ["-1000000000001"], "value": "Описание"}) as reply:
            assert reply.status == 200
            assert reply.headers["Cache-Control"] == "no-store"
        create.assert_awaited_once_with(pool, 831012, [-1000000000001], "Описание")

        async with client.post(_SAVE, json={"stage": "canary"}) as reply:
            assert reply.status == 200
        save.assert_awaited_once_with(pool, 831012, _PLAN_ID, "canary")

        save.side_effect = RuntimeError("synthetic error that must not enter the HTTP reply")
        async with client.post(_SAVE, json={"stage": "canary"}) as reply:
            assert reply.status == 500
            assert "synthetic error" not in await reply.text()
