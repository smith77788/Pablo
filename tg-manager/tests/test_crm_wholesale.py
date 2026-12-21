"""Скрытые оптовики: без ИИ, клиентам ничего не уходит, решает владелец."""
import asyncio
import json
from pathlib import Path

from services import crm_weekly as W
from services import crm_wholesale as ws


def _o(chat, total, cur="UAH", qty=1, name="", user=""):
    return {"customer_chat_id": chat, "customer_name": name, "customer_username": user,
            "total_cents": total, "currency": cur,
            "items": [{"name": "товар", "qty": qty, "price_cents": total}]}


def _shop(n=12, total=1000, cur="UAH"):
    return [_o(1000 + i, total, cur) for i in range(n)]


def test_median_and_shop_needs_ten_orders():
    assert ws._median([5, 1, 3]) == 3 and ws._median([1, 2, 3, 4]) == 2.5 and ws._median([]) is None
    assert ws.shop_medians(_shop(9)) == {}
    assert ws.shop_medians(_shop(10)) == {"UAH": 1000}


def test_is_wholesale_thresholds():
    big = [_o(1, 3000)] * 3
    assert ws.is_wholesale(big, 1000)
    assert ws.signal(big, 1000) == {"orders": 3, "times": 3, "qty": None}
    assert not ws.is_wholesale([_o(1, 2900)] * 3, 1000)          # меньше чем в 3 раза
    assert not ws.is_wholesale([_o(1, 9000)] * 2, 1000)          # только 2 заказа
    assert not ws.is_wholesale(big, None)                         # не с чем сравнить


def test_qty_rule_and_items_as_json_string():
    o = _o(1, 500)
    o["items"] = json.dumps([{"name": "a", "qty": 2}, {"name": "b", "qty": "12"}])
    orders = [o, _o(1, 500), _o(1, 500)]
    assert ws.max_qty(o) == 12
    assert ws.signal(orders, 1000) == {"orders": 3, "times": None, "qty": 12}
    assert not ws.is_wholesale([_o(1, 500, qty=9)] * 3, 1000)
    assert ws.max_qty({"items": "не json"}) == 0


def test_currencies_are_not_mixed():
    # в USD у магазина мало заказов — сравнивать не с чем
    orders = _shop(12) + [_o(7, 50000, "USD", name="Иван")] * 3
    assert ws.find(orders) == []
    # три больших заказа в UAH считаются только против UAH
    orders = _shop(12) + [_o(7, 5000, "uah", name="Иван")] * 3 + _shop(12, total=100000, cur="USD")
    found = ws.find(orders)
    assert [(f["name"], f["times"]) for f in found] == [("Иван", 5)]
    # два заказа в одной валюте и один в другой — это не 3 заказа
    orders = _shop(12) + _shop(12, cur="USD") + [_o(8, 9000)] * 2 + [_o(8, 9000, "USD")]
    assert ws.find(orders) == []


def test_line_names_escaping_and_more():
    orders = (_shop(12) + [_o(1, 4000, name="Иван <b>")] * 5
              + [_o(2, 500, qty=12, user="@olga")] * 3 + [_o(3, 3500)] * 4
              + [_o(4, 3000, user="petr")] * 3)
    t = ws.line(ws.find(orders))
    assert t.startswith("📦 Похоже на оптовиков: Иван &lt;b&gt; (5 заказов, обычно в 4 раза больше среднего), ")
    assert "без имени (4 заказа, обычно в 3 раза больше среднего)" in t
    assert "@olga" in t or "@petr" in t
    assert "и ещё 1." in t and "клиентам ничего не уходит" in t
    assert ws.line([]) is None
    one = ws.line([{"name": "@olga", "orders": 3, "times": None, "qty": 12}])
    assert "@olga (по 12 шт.). Стоит предложить" in one and "и ещё" not in one


def test_plural():
    assert [ws.orders_word(n) for n in (1, 2, 5, 11, 21, 22, 112)] == [
        "1 заказ", "2 заказа", "5 заказов", "11 заказов", "21 заказ", "22 заказа", "112 заказов"]
    assert "в 5 раз больше" in ws._who({"name": "x", "orders": 3, "times": 5, "qty": None})


def test_weekly_line_query_and_wiring():
    class Pool:
        async def fetch(self, sql, owner):
            assert "status <> 'cancelled'" in sql and "90 days" in sql and owner == 5
            return _shop(12) + [_o(1, 4000, name="Аня")] * 3
    assert "Аня (3 заказа" in asyncio.run(ws.weekly_line(Pool(), 5))
    assert "anthropic" not in Path(ws.__file__).read_text()
    assert "crm_wholesale" in Path(W.__file__).read_text()
    t = W.digest_text({"wholesale": "📦 Похоже на оптовиков: x"})
    assert "📦 Похоже на оптовиков: x" in t
