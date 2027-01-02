"""Рой: вход одного владельца не отправляет людей в бота другого.

`db.get_weighted_routing_target` выбирал цель по имени кластера и флагу роя
среди ботов ВСЕХ владельцев. Кластер — свободное имя, по умолчанию у всех
'default', поэтому /start во входном боте владельца A мог прислать человеку
ссылку на бота владельца B. Теперь цель — только из ботов того же владельца.
Нужен INFRAGRAM_TEST_DSN, как у остальных postgres-тестов.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER_A, OWNER_B = 990_557_001, 990_557_002
ENTRY_A, TARGET_A, FOREIGN_B = 9905570011, 9905570012, 9905570021


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _clean(pool):
    ids = [ENTRY_A, TARGET_A, FOREIGN_B]
    await pool.execute("DELETE FROM bot_routing_weights WHERE bot_id = ANY($1::bigint[])", ids)
    await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", ids)


async def _bot(pool, bot_id, owner, role):
    await pool.execute(
        "INSERT INTO managed_bots(token, bot_id, username, is_active, added_by, "
        "swarm_enabled, bot_role, cluster) VALUES($1,$2,$3,TRUE,$4,TRUE,$5,'default')",
        f"1234:swarm-test-{bot_id}", bot_id, f"swarm_{bot_id}", owner, role)


def test_the_target_is_always_a_bot_of_the_same_owner():
    import asyncpg
    from database import db

    async def body():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        await _clean(pool)
        try:
            await _bot(pool, ENTRY_A, OWNER_A, "entry")
            await _bot(pool, FOREIGN_B, OWNER_B, "conversion")
            # Чужой бот с огромным весом: раньше он выигрывал почти всегда.
            await db.set_routing_weight(pool, FOREIGN_B, 1000.0)
            for _ in range(20):
                assert await db.get_weighted_routing_target(pool, "default", ENTRY_A) is None
            await _bot(pool, TARGET_A, OWNER_A, "conversion")
            for _ in range(20):
                got = await db.get_weighted_routing_target(pool, "default", ENTRY_A)
                assert got and int(got["bot_id"]) == TARGET_A
        finally:
            await _clean(pool)
            await pool.close()
    _run(body())
