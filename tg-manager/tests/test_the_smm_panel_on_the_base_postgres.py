"""SMM-панели — на НАСТОЯЩЕМ Postgres.

Заглушка не покажет главного: ключ в базе лежит зашифрованным (и
расшифровывается обратно), чужая панель не видна и не удаляется, а
незакрытый заказ действительно держит панель.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_559_201
_OTHER = 990_559_202
_KEY = "synthetic-panel-key-not-a-real-secret"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM promo_orders WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM smm_panels WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])


async def _panel(pool, owner, name="Панель"):
    from services.token_vault import encrypt_token
    return await pool.fetchval(
        "INSERT INTO smm_panels(owner_id, name, api_url, api_key_enc, service_id) "
        "VALUES($1,$2,'https://panel.example/api/v2',$3,'123') RETURNING id",
        owner, name, encrypt_token(_KEY))


def test_ключ_лежит_зашифрованным_и_читается_обратно():
    from services.token_vault import decrypt_token

    async def body():
        pool = await _pool()
        try:
            pid = await _panel(pool, _ME)
            stored = await pool.fetchval(
                "SELECT api_key_enc FROM smm_panels WHERE id=$1", pid)
            assert stored and _KEY not in stored, "ключ не должен лежать как есть"
            assert decrypt_token(stored) == _KEY
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужая_панель_не_находится_по_владельцу():
    async def body():
        pool = await _pool()
        try:
            theirs = await _panel(pool, _OTHER, "Чужая")
            mine = await pool.fetchrow(
                "SELECT id FROM smm_panels WHERE id=$1 AND owner_id=$2", theirs, _ME)
            assert mine is None
            gone = await pool.fetchval(
                "DELETE FROM smm_panels WHERE id=$1 AND owner_id=$2 RETURNING id",
                theirs, _ME)
            assert gone is None
            assert await pool.fetchval(
                "SELECT COUNT(*) FROM smm_panels WHERE id=$1", theirs) == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_незакрытый_заказ_держит_панель():
    async def body():
        pool = await _pool()
        try:
            pid = await _panel(pool, _ME)
            await pool.execute(
                "INSERT INTO promo_orders(owner_id, keyword, status, smm_panel_id) "
                "VALUES($1,'ключ','boosting',$2)", _ME, pid)
            busy = await pool.fetchval(
                "SELECT COUNT(*) FROM promo_orders WHERE owner_id=$1 "
                "AND smm_panel_id=$2 AND COALESCE(status,'waiting') "
                "NOT IN ('cancelled','transferred')", _ME, pid)
            assert busy == 1
            await pool.execute(
                "UPDATE promo_orders SET status='transferred' WHERE smm_panel_id=$1", pid)
            free = await pool.fetchval(
                "SELECT COUNT(*) FROM promo_orders WHERE owner_id=$1 "
                "AND smm_panel_id=$2 AND COALESCE(status,'waiting') "
                "NOT IN ('cancelled','transferred')", _ME, pid)
            assert free == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_баланс_и_отметка_проверки_сохраняются():
    async def body():
        pool = await _pool()
        try:
            pid = await _panel(pool, _ME)
            await pool.execute(
                "UPDATE smm_panels SET balance=$1, last_checked=NOW() "
                "WHERE id=$2 AND owner_id=$3", 12.5, pid, _ME)
            row = await pool.fetchrow(
                "SELECT balance, last_checked FROM smm_panels WHERE id=$1", pid)
            assert float(row["balance"]) == 12.5
            assert row["last_checked"] is not None
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
