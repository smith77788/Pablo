"""Архив экосистемы — на НАСТОЯЩЕМ Postgres.

Заглушка подтвердит что угодно. База отвечает на три вопроса: статус
действительно меняется и возвращается обратно, участники сети при этом
остаются на месте (архив — не удаление), и чужая экосистема не трогается.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_558_311
_OTHER = 990_558_312


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM ecosystem_members WHERE ecosystem_id IN "
        "(SELECT id FROM ecosystems WHERE owner_id = ANY($1::bigint[]))",
        [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM ecosystems WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])


async def _make(pool, owner, name="Сеть"):
    return await pool.fetchval(
        "INSERT INTO ecosystems(owner_id, name, status) VALUES($1,$2,'active') "
        "RETURNING id", owner, name)


async def _archive(pool, eco_id, owner, archived=True):
    return await pool.fetchval(
        "UPDATE ecosystems SET status=$1, updated_at=NOW() "
        "WHERE id=$2 AND owner_id=$3 RETURNING id",
        "archived" if archived else "active", eco_id, owner)


def test_статус_меняется_и_возвращается():
    async def body():
        pool = await _pool()
        try:
            eco = await _make(pool, _ME)
            assert await _archive(pool, eco, _ME) == eco
            assert await pool.fetchval(
                "SELECT status FROM ecosystems WHERE id=$1", eco) == "archived"
            assert await _archive(pool, eco, _ME, archived=False) == eco
            assert await pool.fetchval(
                "SELECT status FROM ecosystems WHERE id=$1", eco) == "active"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_участники_сети_остаются_на_месте():
    async def body():
        pool = await _pool()
        try:
            eco = await _make(pool, _ME)
            await pool.execute(
                "INSERT INTO ecosystem_members"
                "(ecosystem_id, owner_id, object_type, object_id) "
                "VALUES($1,$2,'bot',$3)", eco, _ME, 777_000_111)
            await _archive(pool, eco, _ME)
            left = await pool.fetchval(
                "SELECT COUNT(*) FROM ecosystem_members WHERE ecosystem_id=$1", eco)
            assert left == 1, "архив не трогает участников — это не удаление"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужая_экосистема_не_архивируется():
    async def body():
        pool = await _pool()
        try:
            eco = await _make(pool, _OTHER, "Чужая")
            assert await _archive(pool, eco, _ME) is None
            assert await pool.fetchval(
                "SELECT status FROM ecosystems WHERE id=$1", eco) == "active"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
