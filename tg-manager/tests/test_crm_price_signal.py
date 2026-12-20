"""Цена из реальных ответов: подсказка владельцу, цену CRM не меняет, без ИИ."""
from pathlib import Path

from services import crm_price_signal as ps

PRODUCTS = [{"id": 1, "name": "Ароматическая свеча", "sku": ""},
            {"id": 2, "name": "Мыло ручной работы", "sku": ""}]


def _dialog(reply):
    h = [{"role": "user", "content": "сколько стоит свеча?"},
         {"role": "assistant", "content": "Ароматическая свеча стоит 450 грн"}]
    if reply is not None:
        h.append({"role": "user", "content": reply})
    return {"history": h}


def test_reaction():
    assert ps.reaction("Дороговато, а скидка есть?") == "expensive"
    assert ps.reaction("Беру!") == "agree"
    assert ps.reaction("а какой запах?") == "other"
    assert ps.reaction(None) == "silent"


def test_high_price_line():
    dialogs = [_dialog("дорого") for _ in range(5)] + [_dialog("беру")] + [_dialog("а цвет?")] * 3
    c = ps.collect(dialogs, PRODUCTS)
    assert c[1]["offers"] == 9 and c[1]["expensive"] == 5 and c[1]["agree"] == 1
    t = ps.line(c)
    assert "«Ароматическая свеча»" in t and "высока" in t and "CRM цену не меняет" in t


def test_easy_price_and_too_little_data():
    c = ps.collect([_dialog("беру")] * 7 + [_dialog("а доставка?")] * 2, PRODUCTS)
    assert ps.verdict(c[1]) == "low" and "поднять" in ps.line(c)
    assert ps.line(ps.collect([_dialog("дорого")] * 3, PRODUCTS)) is None


def test_ignores_answers_without_price_or_with_two_products():
    two = {"history": [{"role": "assistant", "content": "Свеча ароматическая 450 грн, мыло ручной работы 120 грн"},
                       {"role": "user", "content": "дорого"}]}
    noprice = {"history": [{"role": "assistant", "content": "Ароматическая свеча есть в наличии"},
                           {"role": "user", "content": "дорого"}]}
    assert ps.collect([two, noprice], PRODUCTS) == {}


def test_wiring():
    root = Path(ps.__file__).parents[1]
    assert "anthropic" not in Path(ps.__file__).read_text()
    assert "crm_price_signal" in (root / "services/crm_weekly.py").read_text()
