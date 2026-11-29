"""История позиций листается смещением, а не ростом собственного потолка.

Экран истории замеров запрашивал страницу и «догружал» её, ПРИБАВЛЯЯ к
запрашиваемому limit по 60 с ограничением 365. Отсюда два следствия, которые
видит владелец: на пределе кнопка «Показать ещё» остаётся и перестаёт что-либо
менять, а замеры за 365-м недостижимы вовсе — при ежедневном замере это чуть
больше года наблюдений, и дальше история просто обрывается без объяснения.
Плюс каждое нажатие перекачивало всё с начала.

Отдельная ловушка этого места — порядок: `ORDER BY checked_at DESC` без
однозначного довеска. Двух замеров в одну секунду достаточно, чтобы порядок
равных значений Postgres не обещал, и тогда страницы по смещению начинают
повторять и терять строки. Поэтому здесь есть проверка поведением на живой
базе, а не только по тексту.
"""
from __future__ import annotations

import asyncio
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = open(os.path.join(ROOT, "services", "ranking_engine.py"),
              encoding="utf-8").read()
HANDLER = open(os.path.join(ROOT, "services", "mini_app_ranking.py"),
               encoding="utf-8").read()
SCREEN = open(os.path.join(ROOT, "mini_app", "screens", "ranking_history.js"),
              encoding="utf-8").read()

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


def _history_sql() -> str:
    i = ENGINE.index("async def get_position_history(")
    m = re.search(r'"""(SELECT sr\.position.*?)"""', ENGINE[i:], re.S)
    assert m, "запрос истории изменил форму — проверка ослепла"
    return " ".join(m.group(1).split())


def test_the_query_takes_an_offset_and_a_total_order():
    sql = _history_sql()
    assert "OFFSET" in sql.upper(), "у страницы истории нет смещения"
    m = re.search(r"order by (.*?) limit", sql, re.I)
    assert m, f"у запроса нет сортировки: {sql}"
    keys = [k.strip().lower() for k in m.group(1).split(",")]
    assert keys[-1].startswith("sr.id"), (
        "нет однозначного довеска в сортировке — страницы будут повторять и "
        "терять замеры: " + m.group(1))


def test_the_handler_passes_the_offset_through():
    i = HANDLER.index("async def ranking_history(")
    body = HANDLER[i:HANDLER.index("\n    async def ", i + 10)]
    assert "_list_offset(request)" in body, "ручка не читает смещение"
    assert "get_position_history(pool, uid, kw_id, limit, offset)" in body, (
        "смещение не доходит до запроса")
    assert "_page_meta(offset," in body, "итог страницы считается от нуля"


def test_the_screen_pages_instead_of_growing_the_limit():
    assert "offset=" in SCREEN, "экран не листает смещением"
    i = SCREEN.index("async function rkhMore(")
    more = SCREEN[i:SCREEN.index("\nfunction ", i)]
    assert "RKH_ROWS.length" in more, "смещение берётся не от числа строк"
    assert "RKH_ROWS.push" in more, (
        "страница не доклеивается — экран снова перекачивает всё с начала")
    # Повторы: страница может перехлестнуться, если между запросами добавился
    # свежий замер, и тогда одна и та же строка пришла бы дважды.
    assert "seen" in more and "has(" in more, "повторы страниц не отсекаются"


@live
def test_postgres_pages_without_repeats_or_gaps():
    """Семьдесят замеров в ОДНУ секунду: две страницы обязаны дать все 70.

    Про силу этой проверки честно: контроль (снять `sr.id DESC`) её НЕ
    краснит — на таком наборе Postgres возвращает строки в порядке чтения
    таблицы, и он случайно совпадает. Значит доказывает она не нужность
    довеска, а отсутствие пропусков и повторов у страниц как они есть;
    нужность довеска держит проверка по тексту выше. Обещать больше нельзя:
    порядок равных значений Postgres не обещает ни в ту, ни в другую
    сторону, и план запроса на другом объёме будет другим.
    """
    import asyncpg

    from services.ranking_engine import get_position_history

    uid = 991782

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            bot = 991782001
            kw = await conn.fetchval(
                """INSERT INTO tracked_keywords(owner_id, bot_id, keyword)
                   VALUES($1, $2, 'контроль смещения') RETURNING id""", uid, bot)
            # Одно и то же время у всех: именно так ломается сортировка без
            # однозначного довеска.
            for n in range(70):
                await conn.execute(
                    """INSERT INTO search_rankings(keyword_id, bot_id, position,
                           checked_at)
                       VALUES($1, $2, $3, '2026-01-01 12:00:00+00')""",
                    kw, bot, n + 1)
            first = await get_position_history(conn, uid, kw, 60, 0)
            second = await get_position_history(conn, uid, kw, 60, 60)
            return [r["position"] for r in first], [r["position"] for r in second]
        finally:
            await conn.execute(
                "DELETE FROM search_rankings WHERE keyword_id IN "
                "(SELECT id FROM tracked_keywords WHERE owner_id=$1)", uid)
            await conn.execute("DELETE FROM tracked_keywords WHERE owner_id=$1", uid)
            await conn.close()

    first, second = asyncio.run(run())
    assert len(first) == 60 and len(second) == 10, (len(first), len(second))
    got = first + second
    assert len(set(got)) == 70, (
        f"страницы повторили замеры: уникальных {len(set(got))} из 70")
    assert set(got) == set(range(1, 71)), "часть замеров не попала ни в одну страницу"
