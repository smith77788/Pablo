"""Переписка помнит, из какой рассылки пришёл человек.

Оператор открывал разговор и не знал главного: ответил человек на нашу
рассылку или написал сам, какой текст он получил и сколько раз мы его уже
трогали. Журнал отправок это знает — осталось прочитать его со стороны
человека и сказать словами.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from services import campaign_origin as co

ROOT = Path(__file__).resolve().parents[1]

SENT = dt.datetime(2026, 12, 20, 9, 30, tzinfo=dt.timezone.utc)


def _row(**kw):
    base = {"campaign_id": 7, "name": "Зимняя серия", "sent_at": SENT,
            "variant": None, "campaigns": 1}
    base.update(kw)
    return base


def test_пустому_журналу_происхождения_нет():
    assert co.shape(None) is None
    assert co.shape({}) is None
    assert co.shape(_row(campaign_id=None)) is None, (
        "строка без кампании — это не происхождение, а мусор"
    )


def test_рассказывает_кампанию_дату_и_число_касаний():
    got = co.shape(_row(campaigns=3))
    assert got["campaign_id"] == 7
    assert got["name"] == "Зимняя серия"
    assert got["sent_at"] == SENT.isoformat(), "время уезжает наружу строкой ISO"
    assert got["campaigns"] == 3


def test_безымянная_кампания_не_оставляет_пустую_строку():
    assert co.shape(_row(name="   "))["name"] == "Без названия"
    long = co.shape(_row(name="я" * 500))["name"]
    assert len(long) == co.NAME_LIMIT, "чужое имя не растягивает экран"


def test_вариант_подписан_той_же_буквой_что_в_отчёте():
    from services.dm_variants import label
    assert co.shape(_row(variant=0))["variant"] == label(0)
    assert co.shape(_row(variant=1))["variant"] == label(1)
    assert "variant" not in co.shape(_row(variant=None)), (
        "кампания без вариантов не должна называть вариант"
    )


def test_счёт_касаний_не_бывает_меньше_одного():
    # Подзапрос считает кампании отдельно, и ноль здесь означал бы, что мы
    # этому человеку не писали — при том, что строку отправки мы читаем.
    assert co.shape(_row(campaigns=0))["campaigns"] == 1
    assert co.shape(_row(campaigns=None))["campaigns"] == 1


@pytest.mark.asyncio
async def test_сбой_журнала_не_ломает_переписку():
    class Broken:
        async def fetchrow(self, *a):
            raise RuntimeError("нет связи")
    assert await co.for_peer(Broken(), 1, 2) is None


@pytest.mark.asyncio
async def test_выборка_скоупится_по_владельцу_и_человеку():
    class Pool:
        async def fetchrow(self, q, *a):
            self.q, self.args = q, a
            return _row()
    pool = Pool()
    got = await co.for_peer(pool, 42, 777)
    assert got["campaign_id"] == 7
    assert pool.args == (42, 777)
    assert "c.owner_id = $1" in pool.q, "чужая рассылка в чужую переписку не попадёт"
    assert "l.status = 'sent'" in pool.q, (
        "«пытались и не дошло» происхождением не является"
    )


def test_переписка_спрашивает_журнал_и_молчит_когда_нечего_сказать():
    src = (ROOT / "services" / "unified_inbox.py").read_text("utf-8")
    assert "campaign_origin" in src and "for_peer(pool, uid, pid)" in src
    assert '**({"origin": origin} if origin else {}),' in src, (
        "ключ без происхождения заставил бы экран печатать пустую плашку"
    )


def test_экран_называет_рассылку_и_не_считает_одну_рассылку_серией():
    js = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "function _ibOriginLine(o)" in js
    assert "_ibOriginLine(d.origin)" in js
    assert "Из рассылки" in js
    assert "if (!o || !o.campaign_id) return ''" in js
    assert "if (n > 1)" in js, "«всего рассылок: 1» — шум"
    # Монолит index.html только худеет: строка живёт в модуле.
    assert "_ibOriginLine" not in html
