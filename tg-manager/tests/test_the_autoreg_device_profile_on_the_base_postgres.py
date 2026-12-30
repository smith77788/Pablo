"""Параметры устройства авторега — на НАСТОЯЩЕМ Postgres.

Заглушка не покажет главного: закрепление владельца живёт одной строкой
(повторная запись не плодит вторую), «авто» ложится как NULL и читается как
пустота, а чужая строка не видна.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _OTHER = 990_557_501, 990_557_502


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute(
        "DELETE FROM autoreg_device_profiles WHERE owner_id = ANY($1::bigint[])",
        [_OWNER, _OTHER])
    return pool


def test_закрепление_живёт_одной_строкой_и_перезаписывается():
    from database import db

    async def body():
        pool = await _pool()
        try:
            await db.set_autoreg_device_profile(pool, _OWNER, "Samsung", "12.9.1")
            await db.set_autoreg_device_profile(pool, _OWNER, "Xiaomi", "12.9.1")
            rows = await pool.fetchval(
                "SELECT COUNT(*) FROM autoreg_device_profiles WHERE owner_id=$1", _OWNER)
            assert rows == 1, "повторная запись не должна плодить вторую строку"
            got = await db.get_autoreg_device_profile(pool, _OWNER)
            assert got == {"manufacturer": "Xiaomi", "app_version": "12.9.1"}
        finally:
            await pool.close()

    _run(body())


def test_авто_ложится_как_null():
    from database import db

    async def body():
        pool = await _pool()
        try:
            await db.set_autoreg_device_profile(pool, _OWNER, "Samsung", "12.9.1")
            await db.set_autoreg_device_profile(pool, _OWNER, None, None)
            got = await db.get_autoreg_device_profile(pool, _OWNER)
            assert got == {"manufacturer": None, "app_version": None}
        finally:
            await pool.close()

    _run(body())


def test_чужое_закрепление_не_читается():
    from database import db

    async def body():
        pool = await _pool()
        try:
            await db.set_autoreg_device_profile(pool, _OTHER, "Samsung", "12.9.1")
            assert await db.get_autoreg_device_profile(pool, _OWNER) is None
        finally:
            await pool.close()

    _run(body())
