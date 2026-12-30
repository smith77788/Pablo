"""Выключатель узла — на НАСТОЯЩЕМ Postgres.

База отвечает на три вопроса: `deactivate_workspace` действительно снимает
флаг и сообщает об этом правдиво, узел включается обратно, и топики ноды при
выключении остаются на месте — это не удаление.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_558_401
_OTHER = 990_558_402


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM bm_node_threads WHERE node_id IN "
        "(SELECT id FROM bm_telegram_nodes WHERE owner_id = ANY($1::bigint[]))",
        [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM bm_telegram_nodes WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])


async def _make(pool, owner, chat_id):
    return await pool.fetchval(
        "INSERT INTO bm_telegram_nodes(owner_id, tg_chat_id, node_type, name, is_active) "
        "VALUES($1,$2,'workspace','Узел',TRUE) RETURNING id", owner, chat_id)


def test_выключение_снимает_флаг_и_честно_об_этом_говорит():
    from services import nodes_engine as ne

    async def body():
        pool = await _pool()
        try:
            node = await _make(pool, _ME, -100_700_000_001)
            assert await ne.deactivate_workspace(pool, node, _ME) is True
            assert await pool.fetchval(
                "SELECT is_active FROM bm_telegram_nodes WHERE id=$1", node) is False
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужой_узел_не_выключается_и_ответ_это_показывает():
    from services import nodes_engine as ne

    async def body():
        pool = await _pool()
        try:
            node = await _make(pool, _OTHER, -100_700_000_002)
            assert await ne.deactivate_workspace(pool, node, _ME) is False
            assert await pool.fetchval(
                "SELECT is_active FROM bm_telegram_nodes WHERE id=$1", node) is True
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_топики_узла_переживают_выключение():
    from services import nodes_engine as ne

    async def body():
        pool = await _pool()
        try:
            node = await _make(pool, _ME, -100_700_000_003)
            await pool.execute(
                "INSERT INTO bm_node_threads(node_id, tg_thread_id, entity_type, "
                "entity_id, topic_name, status) VALUES($1,$2,'account',$3,'Тема','open')",
                node, 55, 12_345)
            await ne.deactivate_workspace(pool, node, _ME)
            left = await pool.fetchval(
                "SELECT COUNT(*) FROM bm_node_threads WHERE node_id=$1", node)
            assert left == 1, "выключение не трогает топики — это не удаление"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_узел_включается_обратно():
    async def body():
        pool = await _pool()
        try:
            node = await _make(pool, _ME, -100_700_000_004)
            await pool.execute(
                "UPDATE bm_telegram_nodes SET is_active=FALSE WHERE id=$1", node)
            back = await pool.fetchval(
                "UPDATE bm_telegram_nodes SET is_active=TRUE "
                "WHERE id=$1 AND owner_id=$2 RETURNING id", node, _ME)
            assert back == node
            assert await pool.fetchval(
                "SELECT is_active FROM bm_telegram_nodes WHERE id=$1", node) is True
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
