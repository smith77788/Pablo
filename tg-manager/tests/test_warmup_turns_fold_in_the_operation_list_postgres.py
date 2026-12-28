"""Плановые ходы прогрева в чатах сворачиваются в сводку по сессиям (S1).

Ход прогрева — отдельная операция, и при активной сессии их сотни в сутки.
Список операций по умолчанию их не отдаёт; сводку — строку на сессию за
период (ходов, удачных, ошибок, последняя причина) — отдаёт
/api/miniapp/operations/warmup_sessions.
Построчно — по warmup_turns=1 или фильтру по типу chat_warmup. Значок «в
работе» и плашка текущей операции ходы не считают.
"""
import json

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_badges, mini_app_operations
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_warmup_turns_fold_into_one_row_per_session(migrated_local_dsn, monkeypatch):
    owner, token = 993411, "1:fixture-warmup-fold"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        async def add(op="chat_warmup", params=None, state="done", label="Прогрев в чате: @c"):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,label)
                   VALUES($1,$2,$3,$4::jsonb,$5) RETURNING id""",
                owner, op, state,
                json.dumps({"session_id": 7, "scheduled": True} if params is None else params), label)

        async def log(op_id, status, message):
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status,message,outcome) "
                "VALUES($1,1,'@c',$2,$3,$4)", op_id, status, message,
                {"ok": "ok", "skip": "nothing_to_say", "error": "flood_wait"}[status])

        t1 = await add()
        await log(t1, "ok", "reply")
        t2 = await add()
        await log(t2, "error", "Telegram попросил паузу: 3 мин")
        t3 = await add()
        await log(t3, "skip", "Новых сообщений в чате нет — ждём участников")
        running = await add(state="running")
        other = await add(params={"session_id": 9, "scheduled": True}, label="Прогрев в чате: @d")
        await log(other, "ok", "reply")
        invite = await add(op="mass_invite", params={}, label="Инвайт")
        # Ход, поставленный не диспетчером, — обычная строка списка.
        manual = await add(params={"session_id": 7})

        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        hdr = {"Authorization": "Bearer " + make_token(owner, token)}
        async with TestClient(TestServer(app)) as client:
            data = await (await client.get("/api/miniapp/operations", headers=hdr)).json()
            ids = {r["id"] for r in data["operations"]}
            assert ids == {invite, manual}
            assert data["total"] == 2
            summary = await (await client.get("/api/miniapp/operations/warmup_sessions",
                                              headers=hdr)).json()
            assert summary["page"]["total"] == 2 and summary["days"] == 1
            by_sid = {r["session_id"]: r for r in summary["sessions"]}
            s7 = by_sid[7]
            assert (s7["turns"], s7["ok"], s7["errors"], s7["active"]) == (4, 1, 1, 1)
            assert s7["last_reason"] == "Новых сообщений в чате нет — ждём участников"
            assert by_sid[9]["turns"] == 1 and by_sid[9]["label"] == "Прогрев в чате: @d"

            rows = await (await client.get("/api/miniapp/operations?warmup_turns=1",
                                           headers=hdr)).json()
            assert {t1, t2, t3, running, other} <= {r["id"] for r in rows["operations"]}

            typed = await (await client.get("/api/miniapp/operations?op_type=chat_warmup",
                                            headers=hdr)).json()
            assert {t1, t2, t3, running, other, manual} == {r["id"] for r in typed["operations"]}

            one = await (await client.get("/api/miniapp/operations?session_id=9",
                                          headers=hdr)).json()
            assert [r["id"] for r in one["operations"]] == [other]
            bad = await client.get("/api/miniapp/operations?session_id=x", headers=hdr)
            assert bad.status == 400

        badges = await mini_app_badges.collect(pool, owner)
        # В работе — только ручной ход и инвайт? Оба done; ход «running» не считается.
        assert badges["operations"] == 0
        assert badges["op"] is None
