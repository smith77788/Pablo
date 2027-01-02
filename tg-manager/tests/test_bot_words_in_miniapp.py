"""«Что пишут боту» в мини-аппе: частые слова подписчиков своего бота.

auto_responder копит слова сообщений в keyword_stats, но смотреть их можно
было только в боте, причём бот брал номер бота из кнопки без проверки
владельца. Мини-апп показывает список только по своему боту и с тарифа
Starter, как бот.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990891, 990892
BOT, OTHER_BOT = 880991001, 880991002


def test_bot_card_offers_words_screen():
    ui = miniapp_source()
    assert "fn:`openBotWords(${bid})`" in ui
    assert "'/api/miniapp/bot/' + id + '/words'" in ui


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_words_are_owner_scoped_and_plan_gated(monkeypatch):
    plan = {"ok": True}

    async def fake_plan(_pool, _uid, _min):
        return plan["ok"]

    from bot.utils import subscription
    monkeypatch.setattr(subscription, "require_plan", fake_plan)

    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_api as M
        from services import mini_app_bot_words as W

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        M._get_uid = lambda r: OWNER
        try:
            for bot, owner in ((BOT, OWNER), (OTHER_BOT, STRANGER)):
                await pool.execute(
                    "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture')",
                    f"{bot}:synthetic-words", bot, owner)
            await pool.execute(
                "INSERT INTO keyword_stats(bot_id, keyword, count) VALUES ($1,'цена',5),($1,'доставка',2),($2,'секрет',9)",
                BOT, OTHER_BOT)
            app = web.Application()
            W.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                r = await client.get(f"/api/miniapp/bot/{BOT}/words")
                d = await r.json()
                assert r.status == 200 and d["locked"] is False
                assert [w["word"] for w in d["words"]] == ["цена", "доставка"]
                assert (d["total_words"], d["total_mentions"]) == (2, 7)
                r = await client.get(f"/api/miniapp/bot/{OTHER_BOT}/words")
                assert r.status == 404 and "секрет" not in await r.text()
                plan["ok"] = False
                r = await client.get(f"/api/miniapp/bot/{BOT}/words")
                d = await r.json()
                assert d["locked"] is True and "words" not in d
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", [BOT, OTHER_BOT])
            await pool.close()

    asyncio.run(go())
