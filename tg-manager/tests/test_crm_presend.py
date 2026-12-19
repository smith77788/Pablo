"""Сверка ответа менеджера до отправки клиенту."""
from __future__ import annotations

import pathlib

from services import crm_presend as P

ROOT = pathlib.Path(__file__).resolve().parents[1]
CAT = [{"name": "Футболка оверсайз чёрная", "sku": "TS-01", "in_stock": True, "stock_qty": 2},
       {"name": "Худи серое", "sku": "HD-7", "in_stock": False, "stock_qty": None},
       {"name": "Кепка", "sku": "", "in_stock": True, "stock_qty": None}]


def test_quantities_and_due():
    assert P.quantities("Да, есть 5, и ещё 3 шт. на складе") == [5, 3]
    assert P.quantities("Цена 1500 грн") == []
    assert P.has_due("Пришлём завтра утром") and P.has_due("отправим в пятницу")
    assert P.has_due("будет через 2 дня") and not P.has_due("спасибо за заказ")


def test_stock_warning_only_for_a_clear_match():
    w = P.stock_warnings("Футболки оверсайз чёрные есть 5 шт", CAT)
    assert w == ["«Футболка оверсайз чёрная»: в ответе 5 шт., а в каталоге 2"]
    assert P.stock_warnings("TS-01 есть 2 шт", CAT) == []
    assert P.stock_warnings("худи серое есть 1", CAT) == ["«Худи серое» в каталоге отмечен как нет в наличии"]
    # Без лимита — молчим; про два товара сразу число неясно — молчим.
    assert P.stock_warnings("кепка есть 50 шт", CAT) == []
    assert P.stock_warnings("футболка оверсайз чёрная и худи серое, есть 9", CAT) == []
    assert P.stock_warnings("есть 9 шт", CAT) == []


def test_promise_warning_needs_a_new_due():
    od = [{"text": "прислать фото", "due_day": "18.12"}]
    assert P.promise_warnings("Ок, понял", od) == []
    assert P.promise_warnings("Пришлю завтра", od) == [
        "Этому клиенту уже обещали и не сделали: «прислать фото» (срок 18.12)"]
    assert P.promise_warnings("Пришлю завтра", []) == []


def test_text_is_escaped_and_says_nothing_was_sent():
    assert P.warning_text([]) is None
    t = P.warning_text(["«<b>x</b>»: в ответе 5 шт."])
    assert "&lt;b&gt;" in t and "Ответ ещё не ушёл клиенту" in t


def test_relay_holds_only_on_warnings():
    src = (ROOT / "bot/handlers/relay.py").read_text(encoding="utf-8")
    i = src.index("warnings = await crm_presend.check(")
    assert src.index("return", i) < src.index("await deliver_operator_reply(message", i)
    h = (ROOT / "bot/handlers/crm_presend.py").read_text(encoding="utf-8")
    assert "find_session_by_forwarded_msg(pool, fwd, callback.from_user.id)" in h
    assert "dp.include_router(crm_presend_handler.router)" in (ROOT / "main.py").read_text(encoding="utf-8")
