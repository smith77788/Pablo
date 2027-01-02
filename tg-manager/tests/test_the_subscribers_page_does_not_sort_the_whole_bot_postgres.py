"""Страница подписчиков бота берётся индексом, а не сортировкой всего бота.

Экран подписчиков сортирует по `last_seen DESC NULLS LAST, user_id` и режет
страницей. У `bot_users` индексы есть, но ни один не совпадает с этим
порядком: `idx_bot_users_bot_first_seen` — по first_seen (лента новых),
`idx_bot_users_active_bot` — частичный по is_active. У бота с десятками тысяч
подписчиков КАЖДАЯ страница сортировала весь его набор, и с появлением поиска
таких запросов стало больше.

Проверка на ЖИВОЙ базе, а не по тексту запроса: разбор SQL не говорит, какой
план выберет Postgres (разбор этого класса — в CLAUDE.md). Запускается только
с `INFRAGRAM_TEST_DSN`; инструкция по локальному Postgres — там же.
"""
from __future__ import annotations

import os
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
MIG = "schema_v581_bot_users_page_index.sql"
BOT = 990778


def test_the_migration_is_present_and_locked():
    sql = (ROOT / MIG).read_text(encoding="utf-8")
    low = " ".join(sql.lower().split())
    assert "idx_bot_users_bot_last_seen" in low
    assert "last_seen desc nulls last" in low, (
        "порядок индекса обязан совпадать с ORDER BY экрана, иначе он не "
        "возьмётся")
    assert "user_id" in low, "без стабильного хвоста страницы по offset плывут"
    checks = (ROOT / "schema_checksums.txt").read_text(encoding="utf-8")
    assert MIG in checks, "миграция не залочена — deploy/scripts/lock_migrations.py"


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="нужна живая база (INFRAGRAM_TEST_DSN)")
async def test_the_page_query_uses_the_index():
    import asyncpg

    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute("DELETE FROM bot_users WHERE bot_id=$1", BOT)
        await conn.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
        await conn.execute(
            "INSERT INTO managed_bots(bot_id, username, added_by, token) "
            "VALUES($1,'idxbot',$1,'x')", BOT)
        await conn.execute(
            "INSERT INTO bot_users(bot_id,user_id,username,first_name,is_active,last_seen) "
            "SELECT $1, g, 'u'||g, 'Имя '||g, TRUE, NOW() - (g || ' minutes')::interval "
            "FROM generate_series(1, 20000) g", BOT)
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bot_users_bot_last_seen "
            "ON bot_users (bot_id, last_seen DESC NULLS LAST, user_id)")
        await conn.execute("ANALYZE bot_users")
        plan = "\n".join(r["QUERY PLAN"] for r in await conn.fetch(
            "EXPLAIN SELECT bu.user_id FROM bot_users bu WHERE bu.bot_id=$1 "
            "ORDER BY bu.last_seen DESC NULLS LAST, bu.user_id LIMIT 50 OFFSET 0",
            BOT))
        assert "idx_bot_users_bot_last_seen" in plan, plan
        assert "Sort" not in plan, "страница всё ещё сортирует весь набор:\n" + plan
    finally:
        await conn.execute("DELETE FROM bot_users WHERE bot_id=$1", BOT)
        await conn.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
        await conn.close()
