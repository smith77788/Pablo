"""Удаление клиента и шаблона на НАСТОЯЩЕМ Postgres: чужое не трогается.

Проверяется то, что заглушкой не проверить: `DELETE ... RETURNING` сообщает,
была ли строка, и значит чужой или уже удалённый объект получает «не
найдено», а не «удалено». Без исправления второй вызов возвращал бы «ok»
и экран показывал бы «✅ Удалено» на несуществующей записи.
"""
from __future__ import annotations

import asyncio
import os
import uuid as _uuid

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_883_501
_OTHER = 990_883_502


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    for t in ("unified_contacts", "asset_templates", "crm_contacts"):
        await pool.execute(
            f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])


async def _contact(pool, owner, *, legacy=None):
    cf = '{}' if legacy is None else '{"legacy_crm_id": "%d"}' % legacy
    return await pool.fetchval(
        "INSERT INTO unified_contacts(id, owner_id, first_name, custom_fields) "
        "VALUES($1,$2,'Синтетический',$3::jsonb) RETURNING id",
        _uuid.uuid4(), owner, cf)


def test_старая_строка_сообщает_что_её_не_было():
    from services.contacts_hub.legacy_crm import forget_legacy_row

    async def body():
        pool = await _pool()
        try:
            lid = await pool.fetchval(
                "INSERT INTO crm_contacts(owner_id, tg_user_id, first_name) "
                "VALUES($1, 7_700_000_001, 'Синтетический') RETURNING id", _ME)
            assert await forget_legacy_row(pool, _ME, lid) is True
            assert await forget_legacy_row(pool, _ME, lid) is False, (
                "второй раз удалять нечего — и об этом надо сказать")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужую_строку_не_удаляет_и_не_отчитывается_об_успехе():
    from services.contacts_hub.legacy_crm import forget_legacy_row

    async def body():
        pool = await _pool()
        try:
            lid = await pool.fetchval(
                "INSERT INTO crm_contacts(owner_id, tg_user_id, first_name) "
                "VALUES($1, 7_700_000_002, 'Чужой') RETURNING id", _OTHER)
            assert await forget_legacy_row(pool, _ME, lid) is False
            left = await pool.fetchval(
                "SELECT COUNT(*) FROM crm_contacts WHERE id=$1", lid)
            assert int(left) == 1, "чужая строка обязана остаться на месте"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_удаление_контакта_возвращает_строку_а_не_просто_успех():
    """Тот же SQL, что в ручке: по нему ручка и отличает 404 от «ok»."""
    async def body():
        pool = await _pool()
        try:
            cid = await _contact(pool, _ME, legacy=4242)
            row = await pool.fetchrow(
                "DELETE FROM unified_contacts WHERE id=$1 AND owner_id=$2 "
                "RETURNING id, custom_fields->>'legacy_crm_id' AS legacy", cid, _ME)
            assert row is not None and row["legacy"] == "4242"
            again = await pool.fetchrow(
                "DELETE FROM unified_contacts WHERE id=$1 AND owner_id=$2 "
                "RETURNING id, custom_fields->>'legacy_crm_id' AS legacy", cid, _ME)
            assert again is None, "второй раз удалять нечего"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужой_контакт_не_удаляется_под_своим_владельцем():
    async def body():
        pool = await _pool()
        try:
            cid = await _contact(pool, _OTHER)
            row = await pool.fetchrow(
                "DELETE FROM unified_contacts WHERE id=$1 AND owner_id=$2 "
                "RETURNING id", cid, _ME)
            assert row is None
            left = await pool.fetchval(
                "SELECT COUNT(*) FROM unified_contacts WHERE id=$1", cid)
            assert int(left) == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
