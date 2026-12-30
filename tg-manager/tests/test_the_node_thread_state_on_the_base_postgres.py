"""Закрытие ветки узла — на НАСТОЯЩЕМ Postgres, с поддельным ответом Telegram.

Ради честности записи: при отказе Telegram статус в базе остаётся прежним,
при подтверждении — меняется, при «темы больше нет» — уходит в архив, а
чужая ветка не трогается вовсе.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_558_901
_OTHER = 990_558_902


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


async def _thread(pool, owner, chat_id, status="open"):
    node = await pool.fetchval(
        "INSERT INTO bm_telegram_nodes(owner_id, tg_chat_id, node_type, name, is_active) "
        "VALUES($1,$2,'workspace','Узел',TRUE) RETURNING id", owner, chat_id)
    return await pool.fetchval(
        "INSERT INTO bm_node_threads(node_id, tg_thread_id, entity_type, entity_id, "
        "topic_name, status) VALUES($1,42,'account',777,'Тема',$2) RETURNING id",
        node, status)


def _fake(monkey_value):
    """Подменить ответ Telegram, не трогая сеть."""
    from services import bot_api as api

    async def _call(*_a, **_kw):
        return monkey_value
    api.close_forum_topic = _call
    api.reopen_forum_topic = _call


def test_отказ_телеграма_не_меняет_запись():
    from services import bot_api as api
    from services import nodes_engine as ne

    async def body():
        pool = await _pool()
        keep = (api.close_forum_topic, api.reopen_forum_topic)
        try:
            tid = await _thread(pool, _ME, -100_700_000_101)
            _fake({"ok": False, "error_code": 500, "description": "Bad Gateway"})
            out = await ne.set_thread_state(pool, None, tid, _ME, True)
            assert out["ok"] is False
            assert await pool.fetchval(
                "SELECT status FROM bm_node_threads WHERE id=$1", tid) == "open"
        finally:
            api.close_forum_topic, api.reopen_forum_topic = keep
            await _clean(pool)
            await pool.close()

    _run(body())


def test_подтверждение_закрывает_ветку():
    from services import bot_api as api
    from services import nodes_engine as ne

    async def body():
        pool = await _pool()
        keep = (api.close_forum_topic, api.reopen_forum_topic)
        try:
            tid = await _thread(pool, _ME, -100_700_000_102)
            _fake({"ok": True, "result": True})
            out = await ne.set_thread_state(pool, None, tid, _ME, True)
            assert out["ok"] is True and out["status"] == "archived"
            assert await pool.fetchval(
                "SELECT status FROM bm_node_threads WHERE id=$1", tid) == "archived"
        finally:
            api.close_forum_topic, api.reopen_forum_topic = keep
            await _clean(pool)
            await pool.close()

    _run(body())


def test_исчезнувшая_тема_уходит_в_архив_с_объяснением():
    from services import bot_api as api
    from services import nodes_engine as ne

    async def body():
        pool = await _pool()
        keep = (api.close_forum_topic, api.reopen_forum_topic)
        try:
            tid = await _thread(pool, _ME, -100_700_000_103)
            _fake({"ok": False, "error_code": 400,
                   "description": "Bad Request: message thread not found"})
            out = await ne.set_thread_state(pool, None, tid, _ME, True)
            assert out["ok"] is True and out["gone"] is True
            assert "уже нет" in out["reason"]
            assert await pool.fetchval(
                "SELECT status FROM bm_node_threads WHERE id=$1", tid) == "archived"
        finally:
            api.close_forum_topic, api.reopen_forum_topic = keep
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужая_ветка_не_находится():
    from services import bot_api as api
    from services import nodes_engine as ne

    async def body():
        pool = await _pool()
        keep = (api.close_forum_topic, api.reopen_forum_topic)
        try:
            tid = await _thread(pool, _OTHER, -100_700_000_104)
            _fake({"ok": True, "result": True})
            out = await ne.set_thread_state(pool, None, tid, _ME, True)
            assert out["found"] is False
            assert await pool.fetchval(
                "SELECT status FROM bm_node_threads WHERE id=$1", tid) == "open"
        finally:
            api.close_forum_topic, api.reopen_forum_topic = keep
            await _clean(pool)
            await pool.close()

    _run(body())
