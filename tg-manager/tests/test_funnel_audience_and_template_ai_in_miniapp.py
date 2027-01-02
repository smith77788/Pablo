"""Две функции бота, которых не было в мини-аппе (паритет 28.12.2026).

* «Рассылка подписчикам цепочки» — в мини-аппе нет аудитории «подписчики
  воронки». Теперь это сегмент рассылки `funnel:<id>` в общей двери
  `broadcaster.segment_clause`: счётчик, предпросмотр и отправка берут одну
  аудиторию, а чужая воронка даёт пустую аудиторию, а не чужих людей.
* «✨ AI-генерация шаблона» — в мини-аппе шаблоны были только ручные.
  Теперь `POST /api/miniapp/template/ai` пишет черновик через ai_gateway,
  с тарифа Starter, как бот.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from services import broadcaster as B
from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


# ── Сегмент «подписчики воронки» ─────────────────────────────────────────────

def test_funnel_segment_is_a_known_narrowing_audience():
    sql, args = B.segment_clause("funnel:12")
    assert "funnel_subscriptions" in sql and "fs.completed=false" in sql
    assert "f.bot_id=bot_users.bot_id" in sql, "воронка обязана быть воронкой этого бота"
    assert "$2" in sql and args == [12]
    assert B.is_known_segment("funnel:12") and B.is_subset_segment("funnel:12")
    sql3, _ = B.segment_clause("funnel:7", next_ph=3)
    assert "$3" in sql3


@pytest.mark.parametrize("bad", ["funnel:", "funnel:abc", "funnel:-1", "funnel:0",
                                 "funnel:99999999999"])
def test_a_broken_funnel_segment_fails_closed(bad):
    """Сломанный номер — пустая аудитория, а не «вся аудитория»."""
    assert B.segment_clause(bad) == (" AND FALSE", [])
    assert not B.is_known_segment(bad)


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_funnel_audience_is_only_active_subscribers_of_this_bots_funnel():
    BOT, OTHER = 880993001, 880993002

    async def go():
        import asyncpg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            for bot, owner in ((BOT, 990901), (OTHER, 990902)):
                await pool.execute(
                    "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture') "
                    "ON CONFLICT DO NOTHING", f"{bot}:synthetic-funnel", bot, owner)
            for uid in (1, 2, 3):
                await pool.execute(
                    "INSERT INTO bot_users(bot_id,user_id) VALUES($1,$2) ON CONFLICT DO NOTHING", BOT, uid)
            await pool.execute(
                "INSERT INTO bot_users(bot_id,user_id) VALUES($1,9) ON CONFLICT DO NOTHING", OTHER)
            mine = await pool.fetchval(
                "INSERT INTO funnels(bot_id,name,trigger_type) VALUES($1,'моя','start') RETURNING id", BOT)
            foreign = await pool.fetchval(
                "INSERT INTO funnels(bot_id,name,trigger_type) VALUES($1,'чужая','start') RETURNING id", OTHER)
            await pool.execute(
                "INSERT INTO funnel_subscriptions(funnel_id,user_id,completed) "
                "VALUES($1,1,false),($1,2,true),($2,3,false),($2,9,false)", mine, foreign)
            assert await B.broadcast_audience_ids(pool, BOT, f"funnel:{mine}") == [1]
            # Чужая воронка на своём боте: подписчик 3 есть у бота, но воронка не его.
            assert await B.broadcast_audience_ids(pool, BOT, f"funnel:{foreign}") == []
        finally:
            await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", [BOT, OTHER])
            await pool.close()

    asyncio.run(go())


def test_composer_offers_funnel_subscribers_and_the_funnel_screen_opens_it():
    ui = miniapp_source()
    assert "o.value = 'funnel:' + fid;" in ui
    assert "openFunnelBroadcast(${Number(f.bot_id)},${_fdId})" in ui
    assert "async function openFunnelBroadcast(botId, funnelId)" in ui


# ── ИИ-черновик шаблона ──────────────────────────────────────────────────────

def _client(monkeypatch, *, plan_ok=True, answer="Привет, {{NAME}}!"):
    from aiohttp import web

    from bot.utils import subscription
    from services import ai_gateway
    from services import mini_app_api as M
    from services import mini_app_template_ai as T

    seen = {}

    async def fake_plan(_pool, _uid, _min):
        seen["plan"] = _min
        return plan_ok

    async def fake_complete(prompt, **kw):
        seen["prompt"], seen["kw"] = prompt, kw
        return answer

    monkeypatch.setattr(subscription, "require_plan", fake_plan)
    monkeypatch.setattr(ai_gateway, "complete", fake_complete)
    monkeypatch.setattr(M, "_get_uid", lambda r: 990777)
    app = web.Application()
    T.setup_routes(app, pool=None)
    return app, seen


def _post(app, body):
    from aiohttp.test_utils import TestClient, TestServer

    async def go():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            r = await client.post("/api/miniapp/template/ai", json=body)
            return r.status, await r.json()
        finally:
            await client.close()
    return asyncio.run(go())


def test_template_ai_writes_a_draft_through_the_gateway(monkeypatch):
    client, seen = _client(monkeypatch)
    status, d = _post(client, {"prompt": "приветствие подписчика"})
    assert status == 200 and d["text"] == "Привет, {{NAME}}!"
    assert "приветствие подписчика" in seen["prompt"]
    from services import ai_gateway, template_ai
    assert seen["kw"]["system"] == template_ai.SYSTEM
    assert seen["kw"]["owner_id"] == 990777 and seen["kw"]["task"] == ai_gateway.TASK_ASSISTANT
    assert seen["plan"] == "starter"


def test_template_ai_refuses_empty_and_locked_and_says_when_ai_is_silent(monkeypatch):
    client, _ = _client(monkeypatch)
    assert _post(client, {"prompt": "  "})[0] == 400
    client, seen = _client(monkeypatch, plan_ok=False)
    status, d = _post(client, {"prompt": "акция"})
    assert status == 402 and "Starter" in d.get("error", "") and "prompt" not in seen
    client, _ = _client(monkeypatch, answer=None)
    assert _post(client, {"prompt": "акция"})[0] == 503


def test_bot_and_miniapp_share_one_template_prompt():
    from bot.handlers import templates as bot_templates
    from services import template_ai
    assert bot_templates._AI_SYSTEM is template_ai.SYSTEM
    ui = miniapp_source()
    assert "'/api/miniapp/template/ai'" in ui and 'onclick="tplAiDraft()"' in ui
