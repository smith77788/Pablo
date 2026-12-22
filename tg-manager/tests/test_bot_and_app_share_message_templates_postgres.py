"""Шаблон, сохранённый в боте, виден в мини-аппе, и наоборот — на живой базе.

Бот хранил шаблоны в message_templates, мини-апп — в asset_templates
(asset_type='post'): у владельца было два несвязанных списка. Теперь бот
пишет и читает asset_templates (database/repos/templates.py), а старые строки
переносит миграция schema_v503.
Нужен INFRAGRAM_TEST_DSN, как у остальных postgres-тестов.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER, OTHER = 990_558_001, 990_558_002
ROOT = pathlib.Path(__file__).resolve().parents[1]


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _clean(pool):
    for t in ("asset_templates", "message_templates"):
        await pool.execute(f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])


def test_one_list_of_templates_for_the_bot_and_the_app():
    import asyncpg
    from database import db

    async def body():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        await _clean(pool)
        try:
            # Бот сохраняет — мини-апп видит (его список читает asset_type='post').
            assert await db.save_template(pool, OWNER, "Привет", "Здравствуйте!")
            assert not await db.save_template(pool, OWNER, "Привет", "дубль"), \
                "название у владельца одно, как и раньше в боте"
            row = await pool.fetchrow(
                "SELECT id, template FROM asset_templates WHERE owner_id=$1 "
                "AND asset_type='post' AND name='Привет'", OWNER)
            tpl = row["template"]
            assert (json.loads(tpl) if isinstance(tpl, str) else tpl)["text"] == "Здравствуйте!"

            # Мини-апп сохраняет — бот видит.
            await pool.execute(
                "INSERT INTO asset_templates(owner_id, asset_type, name, template) "
                "VALUES($1,'post','Из приложения',$2::jsonb)", OWNER,
                json.dumps({"text": "Текст из мини-аппа"}))
            names = {t["name"]: t["text"] for t in await db.get_templates(pool, OWNER)}
            assert names == {"Привет": "Здравствуйте!", "Из приложения": "Текст из мини-аппа"}

            # Шаблоны других типов (бот, канал) в список сообщений не попадают.
            await pool.execute(
                "INSERT INTO asset_templates(owner_id, asset_type, name, template) "
                "VALUES($1,'bot','Бот-шаблон','{}'::jsonb)", OWNER)
            assert len(await db.get_templates(pool, OWNER)) == 2

            tid = int(row["id"])
            assert (await db.get_template(pool, tid, OWNER))["text"] == "Здравствуйте!"
            assert await db.get_template(pool, tid, OTHER) is None
            assert not await db.update_template(pool, tid, OWNER, "Из приложения", "x"), \
                "чужое название не занять"
            assert await db.update_template(pool, tid, OWNER, "Привет", "Добрый день")
            assert (await db.get_template(pool, tid, OWNER))["text"] == "Добрый день"
            assert not await db.delete_template(pool, tid, OTHER)
            assert await db.delete_template(pool, tid, OWNER)
            assert await db.get_template(pool, tid, OWNER) is None
        finally:
            await _clean(pool)
            await pool.close()
    _run(body())


def test_the_migration_moves_old_bot_templates_once():
    import asyncpg

    sql = (ROOT / "schema_v503_templates_one_table.sql").read_text(encoding="utf-8")

    async def body():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        await _clean(pool)
        try:
            await pool.execute(
                "INSERT INTO message_templates(owner_id, name, text) VALUES "
                "($1,'Старый','старый текст'), ($2,'Чужой','чужой текст')", OWNER, OTHER)
            from database import db

            # В транзакции с откатом: миграция переносит строки всех владельцев,
            # а чужие данные базы тестов трогать незачем.
            async with pool.acquire() as conn:
                tx = conn.transaction()
                await tx.start()
                try:
                    await conn.execute(sql)
                    await conn.execute(sql)  # повтор ничего не удваивает
                    got = [(t["name"], t["text"]) for t in await db.get_templates(conn, OWNER)]
                    assert got == [("Старый", "старый текст")]
                    assert [t["name"] for t in await db.get_templates(conn, OTHER)] == ["Чужой"]
                finally:
                    await tx.rollback()
        finally:
            await _clean(pool)
            await pool.close()
    _run(body())
