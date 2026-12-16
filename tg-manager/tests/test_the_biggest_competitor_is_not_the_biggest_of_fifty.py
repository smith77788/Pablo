"""«Больше подписчиков» выбирало крупнейшего среди ПОКАЗАННЫХ пятидесяти.

РАЗРЫВ. Экран конкурентов грузил страницу (`limit=50`) и переупорядочивал её
на клиенте: `CMPT_ROWS.slice().sort(...)`. У владельца с шестьюдесятью
отслеживаемыми каналами «Больше подписчиков» давало крупнейшего из первых
пятидесяти по дате добавления, а самый крупный канал мог не попасть в выдачу
вовсе. При листании становилось хуже: следующая страница приклеивалась к уже
отсортированной, и порядок перемешивался.

ПОПРАВКА. Порядок считает сервер, а из адреса в SQL попадает только ключ из
белого списка (`services/list_sort.py`), потому что подставлять текст запроса
в `ORDER BY` — это инъекция.

Ловушка «роста»: канал без прошлого замера роста не имеет. Если считать его
рост нулём, неизмеренный канал встанет в середину списка, как будто он
измерен и не растёт. Поэтому выражение даёт NULL, а `order_by` дописывает
NULLS LAST.
"""
from __future__ import annotations

import asyncio
import os
import re

import pytest

from services import list_sort
from tests.miniapp_source import api_function, miniapp_source

HTML = miniapp_source()
HANDLER = api_function("competitors_list")

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


# ── Из адреса в SQL попадает только ключ белого списка ─────────────────────

def test_only_a_white_listed_key_reaches_the_order_by():
    assert "last_members" in list_sort.order_by("competitors", "big")
    for junk in ("last_members; DROP TABLE competitors", "username",
                 "", None, "created_at DESC--"):
        got = list_sort.order_by("competitors", junk)
        assert got == list_sort.SORTS["competitors"]["default"][0], (
            f"из запроса в SQL просочилось {junk!r}: {got}")


def test_the_direction_is_only_asc_or_desc():
    got = list_sort.order_by("competitors", "big", "DESC; DELETE FROM competitors")
    assert got.endswith("NULLS LAST") and ";" not in got, got


def test_growth_is_null_where_there_is_nothing_to_compare():
    expr = list_sort.SORTS["competitors"]["grow"][0]
    assert "prev_members IS NOT NULL" in expr, (
        "рост считается и без прошлого замера — неизмеренный канал встанет "
        "в середину, как будто он не растёт")
    assert "NULLS LAST" in list_sort.order_by("competitors", "grow"), (
        "неизмеренные каналы попадут вперёд измеренных")


# ── Ручка сортирует запросом, а не в Python ────────────────────────────────

def test_the_handler_orders_in_sql_over_the_whole_table():
    assert 'list_sort.order_by("competitors"' in HANDLER, (
        "порядок берётся не общей дверью")
    assert "ORDER BY {_order}, id DESC" in HANDLER, (
        "нет однозначного довеска — страницы по смещению начнут повторять и "
        "терять конкурентов")
    assert "OFFSET $3" in HANDLER, "у страницы нет смещения"
    assert "sorted(" not in HANDLER and ".sort(" not in HANDLER, (
        "ручка переупорядочивает уже отобранную страницу")
    assert 'list_sort.options("competitors")' in HANDLER, (
        "экран не узнаёт, какие порядки существуют")


# ── Экран спрашивает порядок у сервера ─────────────────────────────────────

def _loader() -> str:
    i = HTML.index("async function loadCompetitors(")
    return HTML[i:HTML.index("\n}\n", i)]


def test_the_screen_sends_the_key_and_sorts_nothing_itself():
    body = _loader()
    assert "sort=' + encodeURIComponent(sort)" in body, "ключ не уходит на сервер"
    assert ".sort(" not in body, (
        "вернулась сортировка загруженной страницы на клиенте")
    assert "offset='+CMPT_OFFSET" in body, "страница запрашивается без смещения"


def test_changing_the_order_starts_the_list_over():
    body = _loader()
    assert "sort !== CMPT_SORT" in body, (
        "смена порядка доклеится к строкам прошлого порядка")
    assert "CMPT_ROWS = []; CMPT_OFFSET = 0;" in body


def test_the_sort_memory_is_declared():
    """Необъявленная глобальная в strict-блоке — ReferenceError на экране."""
    assert re.search(r"let CMPT_ROWS = \[\], CMPT_OFFSET = 0, CMPT_SORT = ", HTML), (
        "CMPT_SORT присваивается, но не объявлена")


def test_every_option_of_the_selector_is_a_known_key():
    i = HTML.index('<select id="compSort"')
    sel = HTML[i:HTML.index("</select>", i)]
    keys = set(re.findall(r'<option value="([^"]+)"', sel))
    assert keys, "в селекторе не осталось вариантов"
    known = set(list_sort.SORTS["competitors"]) - {"default"}
    assert keys <= known, f"экран предлагает порядок, которого нет на сервере: {keys - known}"


# ── Поведение на живой базе ────────────────────────────────────────────────

@live
def test_the_biggest_channel_comes_first_even_from_the_sixtieth_row():
    """Шестьдесят конкурентов: крупнейший добавлен ПЕРВЫМ.

    Порядок вставки выбран так, чтобы контроль был честным: по умолчанию
    список идёт `created_at DESC, id DESC`, и добавленный первым крупнейший
    канал оказывается шестидесятым, то есть на ВТОРОЙ странице — ровно тот
    случай, который видел владелец. Поставь крупнейшего последним, и
    проверка прошла бы и без сортировки на сервере.
    """
    import asyncpg

    uid = 991783
    order = list_sort.order_by("competitors", "big")
    sql = (f"""SELECT username, last_members, prev_members FROM competitors
               WHERE owner_id=$1 ORDER BY {order}, id DESC LIMIT $2 OFFSET $3""")

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            for n in range(60):
                # Крупнейший добавлен первым: по дате он на 60-м месте.
                size = (60 - n) * 100
                await conn.execute(
                    """INSERT INTO competitors(owner_id, username, last_members,
                           prev_members)
                       VALUES($1, $2, $3, $4)""",
                    uid, f"ctl_big_{n}", size, size - 10)
            first = await conn.fetch(sql, uid, 50, 0)
            second = await conn.fetch(sql, uid, 50, 50)
            return ([(r["username"], r["last_members"]) for r in first],
                    [(r["username"], r["last_members"]) for r in second])
        finally:
            await conn.execute("DELETE FROM competitors WHERE owner_id=$1", uid)
            await conn.close()

    first, second = asyncio.run(run())
    assert first[0] == ("ctl_big_0", 6000), (
        f"первым пришёл не крупнейший канал владельца: {first[0]}")
    assert len(first) == 50 and len(second) == 10, (len(first), len(second))
    names = [u for u, _ in first + second]
    assert len(set(names)) == 60, "страницы повторили конкурентов"


@live
def test_an_unmeasured_channel_does_not_look_like_a_growing_one():
    import asyncpg

    uid = 991784
    order = list_sort.order_by("competitors", "grow")
    sql = (f"""SELECT username FROM competitors WHERE owner_id=$1
               ORDER BY {order}, id DESC""")

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            rows = [("ctl_grow_fast", 5000, 1000),
                    ("ctl_grow_slow", 1200, 1100),
                    ("ctl_grow_falls", 900, 2000),
                    ("ctl_grow_never", None, None),
                    ("ctl_grow_once", 700, None)]
            for username, last, prev in rows:
                await conn.execute(
                    """INSERT INTO competitors(owner_id, username, last_members,
                           prev_members) VALUES($1,$2,$3,$4)""",
                    uid, username, last, prev)
            return [r["username"] for r in await conn.fetch(sql, uid)]
        finally:
            await conn.execute("DELETE FROM competitors WHERE owner_id=$1", uid)
            await conn.close()

    got = asyncio.run(run())
    assert got[:3] == ["ctl_grow_fast", "ctl_grow_slow", "ctl_grow_falls"], got
    assert set(got[3:]) == {"ctl_grow_never", "ctl_grow_once"}, (
        f"неизмеренный канал встал среди измеренных: {got}")
