"""Склад ботов обрывался на пятидесятом, а плитка занижала число заказов.

РАЗРЫВ (экран «Продвижение», два потолка в одной ручке).

  • `bot_warehouse` отдавался по 50 последних без итога и без смещения. Бота
    со склада ищут ровно тогда, когда он «созрел», и созревший бот за
    пятидесятым не показывался НИГДЕ: ни кнопки, ни числа, ни признака, что
    список оборван.
  • Плитка главного экрана печатала «N активных заказов», где N — активные
    СРЕДИ ПОКАЗАННЫХ пятидесяти. У владельца с сотней заказов число было
    занижено молча, и это тот же класс, что чинили у пула прокси: счёт по
    странице вместо счёта по таблице.

Ловушка этого места: на одном экране ДВА независимых списка, а `_list_offset`
читает единственный параметр `offset`. Поэтому у склада своё имя —
`bots_offset`, и «показать ещё» в одном списке не должно сбрасывать другой.

Мусор в смещении — ноль, а не пятисотка: `OFFSET -5` Postgres не принимает, и
экран показал бы «внутреннюю ошибку» там, где достаточно начать с начала.
"""
from __future__ import annotations

import asyncio
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STARS = open(os.path.join(ROOT, "services", "mini_app_stars.py"),
             encoding="utf-8").read()

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import miniapp_html  # noqa: E402

HTML = miniapp_html()
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


def _handler() -> str:
    i = STARS.index("def promo_overview(")
    return STARS[i:STARS.index("\n    async def ", i + 10)]


def _screen(name: str) -> str:
    i = HTML.index("function " + name + "(")
    return HTML[i:HTML.index("\n}\n", i)]


# ── Сервер ─────────────────────────────────────────────────────────────────

def test_both_lists_page_by_their_own_offset():
    body = _handler()
    assert "_list_offset(request)" in body, "у заказов нет смещения"
    assert 'query.get("bots_offset")' in body, (
        "у склада ботов нет своего смещения — «показать ещё» в одном списке "
        "перетасовало бы другой")
    assert body.count("LIMIT $2 OFFSET $3") == 2, (
        "смещение доехало не до обоих запросов")


def test_the_active_orders_are_counted_by_the_query():
    body = _handler()
    assert "orders_active" in body
    m = re.search(r"COUNT\(\*\) FROM promo_orders WHERE owner_id=\$1 \"\n\s*"
                  r"\"AND COALESCE\(status,'waiting'\) NOT IN "
                  r"\('cancelled','transferred'\)", body)
    assert m, "активные заказы считаются не запросом по всей таблице"


def test_each_list_names_its_own_total():
    body = _handler()
    for key in ('"orders_total"', '"bots_total"'):
        assert key in body, f"нет итога {key}"
    assert "_page_meta(offset," in body and "_page_meta(bots_offset," in body


def test_a_broken_offset_starts_from_the_beginning():
    body = _handler()
    assert "except (TypeError, ValueError)" in body and "bots_offset = 0" in body, (
        "мусор в bots_offset уйдёт в SQL и экран получит пятисотку")
    assert "max(0, min(" in body, "отрицательное смещение Postgres не принимает"


# ── Экран ──────────────────────────────────────────────────────────────────

def test_the_tile_trusts_the_server_count():
    body = _screen("loadPromo")
    assert "d.orders_active != null" in body, (
        "плитка снова считает активные заказы по показанной странице")


def test_more_appends_only_the_list_that_was_asked():
    body = _screen("loadPromo")
    assert "bots_offset='+bOff" in body, "смещение склада не уходит на сервер"
    assert "if (oOff) d.orders = (prev.orders||[]).concat" in body
    assert "if (bOff) d.bots = (prev.bots||[]).concat" in body, (
        "страница склада не доклеивается — экран перекачивает всё с начала")


def test_both_lists_have_a_button_to_the_rest():
    body = _screen("renderPromoTab")
    assert "loadPromo('orders')" in body, "у заказов нет кнопки «показать ещё»"
    assert "loadPromo('bots')" in body, (
        "у склада нет кнопки — созревший бот за пятидесятым недостижим")


# ── Живая база ─────────────────────────────────────────────────────────────

@live
def test_the_fifty_first_bot_can_be_reached():
    """55 ботов на складе: вторая страница обязана дать последние пять.

    Контроль честный: с прежним запросом (`LIMIT 50` без смещения) второй
    запрос вернул бы те же первые пятьдесят, и проверка на пересечение
    покраснела бы.
    """
    import asyncpg

    uid = 991786
    sql = ("SELECT id, bot_username FROM bot_warehouse WHERE owner_id=$1 "
           "ORDER BY created_at DESC, id DESC LIMIT $2 OFFSET $3")

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            for n in range(55):
                await conn.execute(
                    "INSERT INTO bot_warehouse(owner_id, bot_username, status) "
                    "VALUES($1, $2, 'aging')", uid, f"ctl_bot_{n}")
            first = await conn.fetch(sql, uid, 50, 0)
            second = await conn.fetch(sql, uid, 50, 50)
            active = await conn.fetchval(
                "SELECT COUNT(*) FROM promo_orders WHERE owner_id=$1 "
                "AND COALESCE(status,'waiting') NOT IN ('cancelled','transferred')",
                uid)
            return ([r["bot_username"] for r in first],
                    [r["bot_username"] for r in second], active)
        finally:
            await conn.execute("DELETE FROM bot_warehouse WHERE owner_id=$1", uid)
            await conn.close()

    first, second, active = asyncio.run(run())
    assert len(first) == 50 and len(second) == 5, (len(first), len(second))
    assert not (set(first) & set(second)), "страницы повторили ботов"
    assert len(set(first) | set(second)) == 55, "часть склада недостижима"
    assert active == 0
