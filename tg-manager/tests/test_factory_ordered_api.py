"""The Mini App preview and queue use the same owner-scoped factory plan."""
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, operation_bus


@pytest.mark.asyncio
async def test_ordered_channel_chat_and_bot_factory_share_the_same_preview(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: 47 if r.headers.get("X-Test-Owner") == "owner" else None)

    async def accounts(pool, sql, owner, ids):
        assert owner == 47 and sorted(ids) == [7, 8]
        return [{"id": 8}, {"id": 7}]

    monkeypatch.setattr(mini_app_api, "_safe_fetch", accounts)
    monkeypatch.setattr(mini_app_api, "_ecosystem_is_mine", AsyncMock(side_effect=lambda p, id, uid: (id, uid) == (61, 47)))
    submit = AsyncMock(return_value=122)
    monkeypatch.setattr(operation_bus, "submit", submit)
    app = web.Application()
    mini_app_api.setup_routes(app, None)
    auth = {"X-Test-Owner": "owner"}
    async with TestClient(TestServer(app)) as c:
        template = "dostavka_moskva"
        for kind in ("channel", "group", "bot"):
            is_bot = kind == "bot"
            payload = {"title": "Доставка Москва", "username_template": template,
                       "for_bot": is_bot, "username_ordered": True, "ordered_count": 2,
                       "bot_username_suffix": "_bot"}
            preview = await c.post("/api/miniapp/factory/name_preview", headers=auth, json=payload)
            assert preview.status == 200, await preview.text()
            route = "/api/miniapp/bot_factory/create_new" if is_bot else "/api/miniapp/channels/bulk_create"
            data = {"account_ids": [7, 8], "name_mode": "keywords"}
            if is_bot:
                data.update({"name_template":"Доставка Москва", "uname_template":template,
                             "description": "Описание", "short_description": "Короткое",
                             "ecosystem_id": 61, "bot_username_suffix": "_bot"})
            else:
                data.update({"title": "Доставка Москва", "username_template":template, "is_group":kind == "group"})
            response = await c.post(route, headers=auth, json=data)
            assert response.status == 200, await response.text()
            _, uid, typ, queued = submit.await_args.args
            assert uid == 47 and typ == ("bot_factory" if is_bot else "bulk_create_channels")
            assert (await preview.json())["items"] == [
                {"title": r["title"], "username": "@" + r["username"]} for r in queued["ordered_name_plan"]
            ]
            if is_bot:
                assert queued["profile"] == {
                    "description":"Описание", "short_description":"Короткое", "ecosystem_id":61
                }
                assert all(r["username"].endswith("_bot") for r in queued["ordered_name_plan"])
                assert (await c.post(route, headers=auth, json={**data, "ecosystem_id":62})).status == 404
            else:
                assert queued["is_group"] == (kind == "group")
                assert (await c.post(route, headers=auth, json={**data, "engage_count":1})).status == 400
    assert submit.await_count == 3
