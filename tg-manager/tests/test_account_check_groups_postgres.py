"""Итог проверки аккаунтов по группам (R8) на настоящей базе.

Массовая проверка из списка аккаунтов отвечала «Результат — в боте», и взять
из итога, например, всех со спам-блоком было нечем. Ручка
/api/miniapp/operation/{id}/check_groups раскладывает аккаунты проверки по
статусу в базе; держим:
  • группы и их id — ровно аккаунты этой проверки и только свои;
  • потеря важнее ограничения, ограничение важнее флуда, флуд — не «живой»;
  • чужая операция — «не найдена», не проверка — отказ, админская по чужому
    срезу — отказ, а не раскладка чужих аккаунтов;
  • «done» — по общему набору завершённых статусов операции.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

OWNER = 880771
OTHER = 880772


async def _seed(pool) -> dict[str, int]:
    await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
    await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
    ids = {}
    for name, owner, status, session, active, cooldown in (
        ("live", OWNER, "active", True, True, False),
        ("live2", OWNER, None, True, True, False),
        ("flood", OWNER, "active", True, True, True),
        ("spam", OWNER, "spamblock", True, True, True),
        ("frozen", OWNER, "frozen", True, True, False),
        ("expired", OWNER, "session_expired", True, True, False),
        ("banned", OWNER, "banned", True, True, False),
        ("nosess", OWNER, "active", False, True, False),
        ("off", OWNER, "active", True, False, False),
        ("unchecked", OWNER, "active", True, True, False),
        ("foreign", OTHER, "active", True, True, False),
    ):
        ids[name] = await pool.fetchval(
            "INSERT INTO tg_accounts (owner_id, phone, session_str, acc_status, is_active, cooldown_until) "
            "VALUES ($1, $2, $3, $4, $5, CASE WHEN $6 THEN now() + interval '1 hour' END) RETURNING id",
            owner, f"+7998{owner % 1000:03d}{len(ids):04d}", "sess" if session else "",
            status, active, cooldown)
    return ids


async def _op(pool, owner, params, status="done", op_type="check_accounts_health"):
    return await pool.fetchval(
        "INSERT INTO operation_queue (owner_id, op_type, status, params, total_items, done_items) "
        "VALUES ($1, $2, $3, $4::jsonb, 9, 4) RETURNING id", owner, op_type, status, json.dumps(params))


def test_check_groups_on_real_tables(monkeypatch):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_api, mini_app_check_groups

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: int(request.headers.get("X-Uid", 0)) or None)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        try:
            ids = await _seed(pool)
            checked = [v for k, v in ids.items() if k != "unchecked"]
            op = await _op(pool, OWNER, {"account_ids": checked, "check_spambot": True})
            running = await _op(pool, OWNER, {"account_ids": [ids["live"]]}, status="running")
            other_op = await _op(pool, OTHER, {"account_ids": [ids["foreign"]]})
            scan = await _op(pool, OWNER, {"account_ids": checked}, op_type="scan_owned_resources")
            admin = await _op(pool, OWNER, {"account_ids": checked, "cross_owner": True})

            app = web.Application()
            mini_app_check_groups.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                async def get(op_id, uid=OWNER):
                    r = await client.get(f"/api/miniapp/operation/{op_id}/check_groups",
                                         headers={"X-Uid": str(uid)})
                    return r.status, await r.json()

                status, d = await get(op)
                assert status == 200 and d["done"] is True and d["status"] == "done"
                groups = {g["code"]: sorted(g["ids"]) for g in d["groups"]}
                assert groups == {
                    "live": sorted([ids["live"], ids["live2"]]),
                    "cooldown": [ids["flood"]],
                    "spamblock": [ids["spam"]],
                    "frozen": [ids["frozen"]],
                    "session_expired": [ids["expired"]],
                    "lost": [ids["banned"]],
                    "no_session": [ids["nosess"]],
                    "off": [ids["off"]],
                }, groups
                # Порядок групп — справочника, «живые» первыми; чужой аккаунт
                # из списка операции не попадает никуда.
                assert [g["code"] for g in d["groups"]][0] == "live"
                assert d["accounts"] == len(checked) - 1
                assert all(g["n"] == len(g["ids"]) for g in d["groups"])

                status, d = await get(running)
                assert status == 200 and d["done"] is False

                assert (await get(other_op))[0] == 404
                assert (await get(op, uid=OTHER))[0] == 404
                assert (await get(scan))[0] == 400
                assert (await get(admin))[0] == 400
                assert (await get("abc"))[0] == 400
                r = await client.get(f"/api/miniapp/operation/{op}/check_groups")
                assert r.status == 401
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
            await pool.close()

    asyncio.run(go())
