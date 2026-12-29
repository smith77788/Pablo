"""Регресс: секция growth мир-снимка реально СЧИТАЕТ отдачу на живой схеме.

PR «отдача роста → организм» сперва фильтровал niche_growth_targets по
колонке created_at, которой в таблице нет (есть joined_at/posted_at) —
UndefinedColumnError. Запрос fail-soft, поэтому снимок не падал, но поля
yield_rate/dead_keywords/yield_low молча ПРОПАДАЛИ, и организм снова ослеп к
росту. Заглушка пула этого не ловит (типы/колонки не проверяются) — нужна
настоящая база. Тест падает без фикса (полей нет) и проходит с ним.
"""
from __future__ import annotations

import asyncio
import glob
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 991701
_LOOP = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _boot():
        conn = await asyncpg.connect(DSN)
        files = ["schema.sql"] + sorted(
            glob.glob("schema_v*.sql"),
            key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1)))
        for f in files:
            try:
                await conn.execute(open(f, encoding="utf-8").read())
            except Exception:
                pass
        await conn.close()
        return await asyncpg.create_pool(DSN, min_size=1, max_size=2)

    try:
        p = _run(_boot())
    except Exception as exc:
        pytest.skip(f"Postgres недоступен: {str(exc)[:120]}")
    yield p
    _run(p.close())


def test_growth_section_computes_yield_on_live_schema(pool):
    async def _go():
        from services.organism import world
        await pool.execute("DELETE FROM niche_growth_targets WHERE owner_id=$1", OWNER)
        # Две группы по выдохшемуся запросу (posted, но не живые) и одна живая.
        await pool.executemany(
            "INSERT INTO niche_growth_targets(owner_id, group_id, keyword, outcome, alive) "
            "VALUES($1,$2,$3,$4,$5)",
            [(OWNER, 1, "ниша", "posted", False),
             (OWNER, 2, "ниша", "posted", False),
             (OWNER, 3, "ниша", "posted", False),
             (OWNER, 4, "живая", "posted", True)])

        g = await world._growth(pool, OWNER)
        # Поля отдачи ОБЯЗАНЫ присутствовать — значит запрос отработал на схеме.
        assert "yield_low" in g, "секция growth не посчитала отдачу (битый запрос?)"
        assert "yield_rate" in g and "dead_keywords" in g
        # «ниша» выдохлась (3 попытки, 0 живых) → счётчик мёртвых ≥1.
        assert int(g["dead_keywords"]) >= 1

        await pool.execute("DELETE FROM niche_growth_targets WHERE owner_id=$1", OWNER)

    _run(_go())
