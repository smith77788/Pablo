"""Страница списка берётся индексом, а не сортировкой всей таблицы.

`list_orders` читает заказы владельца в порядке `created_at DESC, id DESC` и
режет страницей. Индексов у таблицы было три одиночных (owner_id, bot_id,
status), и ни один не совпадал с этим порядком: Postgres брал ВСЕ заказы
владельца и сортировал их целиком на каждый запрос страницы, а на глубоком
смещении ещё и отбрасывал начало. У магазина с десятками тысяч заказов это
сортировка всей истории ради двадцати строк — и ровно по этому пути идут и
экран, и выгрузка CSV, и счётчики чипов.

Замерено на живой базе 13.12.2026, 20 000 заказов:
    без индекса — Seq Scan + Sort (created_at DESC, id DESC);
    с индексом  — Index Scan using bso_owner_created_idx, без Sort вовсе.

То же самое у списка контактов: порядок по умолчанию `first_name, id`, девять
индексов на таблице и ни одного, начинающегося с пары (owner_id, first_name).
Замерено на 30 000 контактов: до — Seq Scan + Sort, после — Index Scan.

Проверка на тексте запроса здесь не значит ничего: план выбирает Postgres, и
«индекс есть» не то же самое, что «индекс используется». Поэтому тест смотрит
на ПЛАН, а не на SQL и не на список индексов.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
ROOT = pathlib.Path(__file__).resolve().parent.parent
MIGRATION = ROOT / "schema_v429_page_order_indexes.sql"


def test_the_migration_is_in_place_and_locked():
    assert MIGRATION.exists(), "миграция индексов страницы заказов исчезла"
    sql = MIGRATION.read_text(encoding="utf-8")
    for idx in ("bso_owner_created_idx", "bso_owner_bot_created_idx",
                "idx_uc_owner_name"):
        assert idx in sql, f"в миграции нет индекса {idx}"
    assert "IF NOT EXISTS" in sql, "повторный накат миграции упадёт"
    manifest = (ROOT / "schema_checksums.txt").read_text(encoding="utf-8")
    assert MIGRATION.name in manifest, (
        "миграция не зафиксирована: python deploy/scripts/lock_migrations.py")


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_the_plan_uses_the_index_and_does_not_sort():
    import asyncpg

    uid = 990429

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            async with pool.acquire() as c:
                await c.execute(MIGRATION.read_text(encoding="utf-8"))
                await c.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", uid)
                await c.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", uid)
                pid = await c.fetchval(
                    "INSERT INTO bot_sales_personas(owner_id, name) "
                    "VALUES ($1,'стенд') RETURNING id", uid)
                # Данных должно быть столько, чтобы планировщику было из чего
                # выбирать: на пустой таблице он возьмёт Seq Scan и будет прав.
                await c.execute(
                    "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id, "
                    "customer_chat_id, status, total_cents, currency, created_at) "
                    "SELECT $1, (i % 5) + 1, $2, 1000 + i, 'new', 100, 'USD', "
                    "       now() - (i || ' minutes')::interval "
                    "  FROM generate_series(1, 20000) i", uid, pid)
                await c.execute("ANALYZE bot_sales_orders")
                plans = []
                for sql, args in (
                    ("EXPLAIN (COSTS OFF) SELECT * FROM bot_sales_orders "
                     "WHERE owner_id=$1 ORDER BY created_at DESC, id DESC "
                     "LIMIT 20 OFFSET 0", (uid,)),
                    ("EXPLAIN (COSTS OFF) SELECT * FROM bot_sales_orders "
                     "WHERE owner_id=$1 AND bot_id=$2 ORDER BY created_at DESC, id DESC "
                     "LIMIT 20 OFFSET 500", (uid, 3)),
                ):
                    rows = await c.fetch(sql, *args)
                    plans.append("\n".join(r["QUERY PLAN"] for r in rows))
                await c.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", uid)
                await c.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", uid)
                return plans
        finally:
            await pool.close()

    first, by_bot = asyncio.new_event_loop().run_until_complete(go())
    assert "bso_owner_created_idx" in first, first
    assert "Sort" not in first, f"страница всё ещё сортирует историю целиком:\n{first}"
    assert "bso_owner_bot_created_idx" in by_bot, by_bot
    assert "Sort" not in by_bot, f"срез по боту сортирует историю целиком:\n{by_bot}"


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_the_contacts_page_uses_the_index_too():
    """Список контактов — тот же класс, та же проверка планом.

    Запрос повторяет то, что строит `contacts_hub.repository.get_contacts`
    при просмотре списка: личные контакты показываются (`include_excluded`),
    поэтому условия `excluded = FALSE` в нём нет — и частичный индекс для
    этого запроса не подошёл бы.
    """
    import asyncpg

    uid = 990430

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            async with pool.acquire() as c:
                await c.execute(MIGRATION.read_text(encoding="utf-8"))
                await c.execute("DELETE FROM unified_contacts WHERE owner_id=$1", uid)
                await c.execute(
                    "INSERT INTO unified_contacts(owner_id, first_name, last_name, "
                    "username, excluded) "
                    "SELECT $1, 'Имя' || (i % 997), 'Фам' || (i % 31), 'u' || i, FALSE "
                    "  FROM generate_series(1, 30000) i", uid)
                await c.execute("ANALYZE unified_contacts")
                rows = await c.fetch(
                    "EXPLAIN (COSTS OFF) SELECT * FROM unified_contacts "
                    "WHERE owner_id=$1 ORDER BY first_name, id LIMIT 50 OFFSET 0", uid)
                plan = "\n".join(r["QUERY PLAN"] for r in rows)
                await c.execute("DELETE FROM unified_contacts WHERE owner_id=$1", uid)
                return plan
        finally:
            await pool.close()

    plan = asyncio.new_event_loop().run_until_complete(go())
    assert "idx_uc_owner_name" in plan, plan
    assert "Sort" not in plan, f"список контактов сортирует таблицу целиком:\n{plan}"
