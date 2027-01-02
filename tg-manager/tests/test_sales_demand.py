"""Карта несостоявшегося спроса (services/sales_demand.py)."""
import os

from services import sales_demand as d

PRICE = [{"name": "Капучино"}, {"name": "Латте на овсяном"}]


def test_просьба_не_из_прайса():
    assert d.asked_item("А есть овсяный раф?") == "овсяный раф"
    assert d.asked_item("У вас есть торт Наполеон до 500 грн?") == "торт Наполеон"
    assert d.price_cents("торт до 500 грн") == 50000
    assert not d.known("овсяный раф", PRICE[:1])
    assert d.known("капучино большой", PRICE)


def test_не_товар_не_записываем():
    for t in ("хочу оформить заказ", "можно оплатить картой", "привет", "есть доставка?",
              "можно оператора"):
        assert d.asked_item(t) is None, t


def test_согласие_только_явное():
    assert d.is_opt_in("сообщите") and d.is_opt_in("Да, напишите пожалуйста")
    assert not d.is_opt_in("да") and not d.is_opt_in("ок")
    assert not d.is_opt_in("напишите мне подробно про все сорта кофе, которые у вас есть сейчас")


def test_группировка_по_основам():
    assert d.norm("Овсяный раф") == d.norm("раф овсяный")


def test_проводка():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "services", "bot_sales_persona.py"), encoding="utf-8").read()
    assert "sales_demand.opt_in(" in src and "sales_demand.note(" in src
    desk = open(os.path.join(root, "services", "sales_desk.py"), encoding="utf-8").read()
    assert "sales_demand.sweep(" in desk


def test_соседняя_точка():
    line = d.sibling_line("овсяный раф", {"name": "Раф овсяный", "price_cents": 9000,
                                          "currency": "UAH", "outlet": "Зерно на Подоле",
                                          "bot": "zerno_podil_bot"})
    assert "«Раф овсяный» за 90 UAH" in line and "https://t.me/zerno_podil_bot" in line
    bare = d.sibling_line("раф", {"name": "Раф", "outlet": "Точка 2"})
    assert bare == "«Раф» есть в нашей точке «Точка 2». Можно оформить там."
