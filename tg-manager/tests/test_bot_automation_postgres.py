"""Правила автоматизации бота через мини-апп — на живой базе.

Создание, включение, выключение и удаление проходят только для своего бота
и своего правила; чужой бот и чужое правило дают 404 и ничего не меняют.
Без тарифа правило не создаётся и не включается, но выключить и удалить
его можно. Повторный запрос «выключить» не включает правило обратно.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_bot_automation, owner_sessions
from services.mini_app_auth import make_token

OWNER, OTHER = 2050071040, 2050071041
BOT, OTHER_BOT = 880771040, 880771041
SECRET = "1:offline-automation-fixture"


@pytest.fixture()
def dsn():
    value = os.getenv("INFRAGRAM_TEST_DSN", "")
    if not value:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    assert urlsplit(value).hostname in {"127.0.0.1", "::1", "localhost"}
    return value


def _auth(uid: int) -> dict:
    return {"Authorization": "Bearer " + make_token(uid, SECRET, sid=f"automation-{uid}")}


@pytest.mark.asyncio
async def test_rules_round_trip_only_for_own_bot(monkeypatch, dsn):
    plan = {"ok": True}

    async def fake_plan(_pool, _uid, _min):
        return plan["ok"]

    import bot.utils.subscription as subscription
    monkeypatch.setattr(subscription, "require_plan", fake_plan)
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setattr(owner_sessions, "_REVOKED", set())
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        for bot, owner in ((BOT, OWNER), (OTHER_BOT, OTHER)):
            await pool.execute(
                "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture')",
                f"{bot}:synthetic-automation", bot, owner)
        funnel = await pool.fetchval(
            "INSERT INTO funnels(bot_id,name,trigger_type) VALUES($1,'Прогрев','start') RETURNING id", BOT)
        foreign_funnel = await pool.fetchval(
            "INSERT INTO funnels(bot_id,name,trigger_type) VALUES($1,'Чужая','start') RETURNING id", OTHER_BOT)
        foreign_rule = await pool.fetchval(
            "INSERT INTO automation_rules(bot_id,name,trigger_type,action_type,action_value) "
            "VALUES($1,'чужое','user_joined','add_tag','x') RETURNING id", OTHER_BOT)
        try:
            app = web.Application()
            mini_app_bot_automation.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                base = f"/api/miniapp/bot/{BOT}/automation"
                r = await client.get(base, headers=_auth(OWNER))
                data = await r.json()
                assert r.status == 200 and data["rules"] == [] and data["can_edit"] is True
                assert [f["id"] for f in data["funnels"]] == [funnel]
                assert {t["key"] for t in data["triggers"]} == set(mini_app_bot_automation.TRIGGERS)

                # Чужой бот невидим и неизменяем.
                r = await client.get(f"/api/miniapp/bot/{OTHER_BOT}/automation", headers=_auth(OWNER))
                assert r.status == 404
                r = await client.post(f"/api/miniapp/bot/{OTHER_BOT}/automation", headers=_auth(OWNER),
                                      json={"trigger_type": "user_joined", "action_type": "add_tag",
                                            "action_value": "x"})
                assert r.status == 404

                # Цепочка другого бота не подходит.
                r = await client.post(base, headers=_auth(OWNER), json={
                    "trigger_type": "keyword", "trigger_value": "цена",
                    "action_type": "subscribe_funnel", "action_value": foreign_funnel})
                assert r.status == 400

                r = await client.post(base, headers=_auth(OWNER), json={
                    "trigger_type": "keyword", "trigger_value": "цена",
                    "action_type": "subscribe_funnel", "action_value": funnel})
                created = await r.json()
                assert r.status == 200 and created["rule"]["is_active"] is True
                rule = created["rule"]["id"]
                stored = await pool.fetchrow("SELECT * FROM automation_rules WHERE id=$1", rule)
                assert (stored["bot_id"], stored["trigger_value"], stored["action_value"]) == (BOT, "цена", str(funnel))

                # Выключение идемпотентно: повтор не включает обратно.
                for _ in range(2):
                    r = await client.post(f"{base}/{rule}/active", headers=_auth(OWNER), json={"active": False})
                    assert r.status == 200 and (await r.json())["is_active"] is False
                assert await pool.fetchval("SELECT is_active FROM automation_rules WHERE id=$1", rule) is False

                # Без тарифа: включить и создать нельзя, удалить можно.
                plan["ok"] = False
                r = await client.post(f"{base}/{rule}/active", headers=_auth(OWNER), json={"active": True})
                assert r.status == 403
                r = await client.post(base, headers=_auth(OWNER), json={
                    "trigger_type": "user_joined", "action_type": "add_tag", "action_value": "new"})
                assert r.status == 403
                plan["ok"] = True

                # Чужое правило через свой бот и чужим входом — не найдено.
                r = await client.post(f"{base}/{foreign_rule}/active", headers=_auth(OWNER), json={"active": False})
                assert r.status == 404
                r = await client.delete(f"/api/miniapp/bot/{OTHER_BOT}/automation/{foreign_rule}", headers=_auth(OWNER))
                assert r.status == 404
                assert await pool.fetchval("SELECT is_active FROM automation_rules WHERE id=$1", foreign_rule) is True
                r = await client.delete(f"{base}/{rule}", headers=_auth(OTHER))
                assert r.status == 404

                r = await client.delete(f"{base}/{rule}", headers=_auth(OWNER))
                assert r.status == 200
                assert await pool.fetchval("SELECT count(*) FROM automation_rules WHERE bot_id=$1", BOT) == 0
                r = await client.delete(f"{base}/{rule}", headers=_auth(OWNER))
                assert r.status == 404

                r = await client.get(base)
                assert r.status == 401
        finally:
            await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", [BOT, OTHER_BOT])


@pytest.mark.asyncio
async def test_rule_limit_per_bot(monkeypatch, dsn):
    async def fake_plan(_pool, _uid, _min):
        return True

    import bot.utils.subscription as subscription
    monkeypatch.setattr(subscription, "require_plan", fake_plan)
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setattr(owner_sessions, "_REVOKED", set())
    monkeypatch.setattr(mini_app_bot_automation, "MAX_RULES_PER_BOT", 2)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        await pool.execute(
            "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture')",
            f"{BOT}:synthetic-automation", BOT, OWNER)
        try:
            app = web.Application()
            mini_app_bot_automation.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                body = {"trigger_type": "user_joined", "action_type": "add_tag", "action_value": "x"}
                codes = []
                for _ in range(3):
                    r = await client.post(f"/api/miniapp/bot/{BOT}/automation", headers=_auth(OWNER), json=body)
                    codes.append(r.status)
                assert codes == [200, 200, 409]
        finally:
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
