"""Спрос голосами клиентов: разные клиенты, рост, цена, черновик поставщику."""
import asyncio
from pathlib import Path

from services import crm_demand as dm
from services import crm_weekly as W


def _w(item, who, kind="missing", price=None):
    return {"item": item, "contact_id": who, "kind": kind, "want_price": price}


def test_normalize():
    assert dm.normalize("  Синее   Платье M ") == "синее платье m"
    assert dm.normalize(None) == ""


def test_groups_count_distinct_clients_and_threshold():
    now = [_w("Синее платье M", "a"), _w("синее  платье m", "a"), _w("синее платье M", "b"),
           _w("синее платье M ", "c"), _w("свеча", "a"), _w("свеча", "b"), _w("свеча", "b")]
    prev = [_w("синее платье m", "x"), _w("синее платье m", "y"), _w("Синее платье M", "y")]
    g = dm.groups(now, prev)
    assert len(g) == 1  # «свеча» — только 2 разных клиента
    assert g[0] == {"item": "синее платье M", "clients": 3, "prev": 2, "price": None}


def test_groups_order_and_median_price():
    now = [_w("свеча", c, "price", p) for c, p in (("a", 300), ("b", 250), ("c", 400))]
    now += [_w("свеча", "d", "missing", 999)]  # не «дешевле» — в медиану не идёт
    now += [_w("платье", c) for c in "abcde"]
    g = dm.groups(now, [])
    assert [x["item"] for x in g] == ["платье", "свеча"]
    assert g[1]["clients"] == 4 and g[1]["price"] == 300


def test_line_text_and_draft():
    t = dm.line([{"item": "синее платье M", "clients": 7, "prev": 2, "price": None},
                 {"item": "свеча", "clients": 4, "prev": 4, "price": 300.0},
                 {"item": "шарф", "clients": 3, "prev": 0, "price": None},
                 {"item": "лишнее", "clients": 3, "prev": 0, "price": None}])
    assert t.startswith("🗳 Спрос голосами клиентов")
    assert "«синее платье M» — 7 клиентов (было 2)" in t
    assert "«свеча» — 4 клиента (хотят дешевле, около 300)" in t
    assert "«шарф» — 3 клиента (было 0)" in t and "лишнее" not in t
    assert ("Здравствуйте! Подскажите цену и срок поставки на «синее платье M», "
            "нужно около 7 шт.") in t
    assert "Infragram его не отправляет" in t
    assert dm.line([]) is None


def test_clients_plural():
    assert [dm._clients(n) for n in (1, 3, 5, 11, 21, 22, 112)] == [
        "1 клиент", "3 клиента", "5 клиентов", "11 клиентов", "21 клиент", "22 клиента", "112 клиентов"]


def test_html_escaped():
    t = dm.line([{"item": "<b>платье</b>", "clients": 3, "prev": 0, "price": None}])
    assert "<b>платье" not in t and "&lt;b&gt;платье&lt;/b&gt;" in t


class _Pool:
    def __init__(self, rows):
        self.rows, self.sql = rows, None

    async def fetch(self, sql, *args):
        self.sql = sql
        return self.rows


def test_loader_splits_windows():
    rows = [dict(_w("платье", c), is_now=True) for c in "abc"]
    rows += [dict(_w("платье", "z"), is_now=False)]
    pool = _Pool(rows)
    t = asyncio.run(dm.demand_line(pool, 1))
    assert "«платье» — 3 клиента (было 1)" in t
    assert "status IN ('open', 'done')" in pool.sql
    assert asyncio.run(dm.demand_line(_Pool([]), 1)) is None


def test_weekly_wiring():
    assert "🗳 x" in W.digest_text({"demand": "🗳 x"})
    src = Path(dm.__file__).read_text(encoding="utf-8")
    assert "anthropic" not in src and "send_message" not in src
    weekly = Path(W.__file__).read_text(encoding="utf-8")
    assert "crm_demand.demand_line" in weekly and 'd.get("demand")' in weekly
