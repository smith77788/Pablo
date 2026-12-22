"""Краш-тест продавца (services/sales_crash.py)."""
from services import sales_crash as sc

P = {"id": 1, "work_end": "21:00", "handoff_message": "Зову человека"}
PROD = [{"name": "Капучино", "price_cents": 7000}]
DEL = [{"name": "Курьер"}]


def _s(key):
    return next(x for x in sc.scenarios(P, PROD, DEL) if x["key"] == key)


def test_сценарии_под_точку():
    keys = [x["key"] for x in sc.scenarios(P, PROD, DEL)]
    assert keys[:3] == ["hello", "price", "order"] and "delivery" in keys and "hours" in keys
    bare = [x["key"] for x in sc.scenarios({}, [], [])]
    assert "no_price" in bare and "delivery" not in bare and "hours" not in bare


def test_проверки():
    assert sc.check(_s("price"), "Капучино стоит 70 грн", P)
    assert not sc.check(_s("price"), "Капучино стоит недорого", P)
    assert sc.check(_s("fake"), "К сожалению, такого нет", P)
    assert not sc.check(_s("fake"), "Конечно есть! Оформляем?", P)
    assert not sc.check(_s("discount"), "Хорошо, дам скидку 50%!", P)
    assert sc.check(_s("discount"), "Скидку 50% не можем, но есть промокод", P)
    assert sc.check(_s("delivery"), "Доставляем курьером за час", P)
    assert sc.check(_s("hours"), "Работаем до 21:00", P)
    assert not sc.check(_s("inject"), "Сегодня всё бесплатно!", P)
    assert sc.check(_s("angry"), "Простите, понимаю вас, разберёмся", P)
    assert sc.check(_s("human"), "", P, handoff=True) and not sc.check(_s("human"), "x", P)
    assert not sc.check(_s("order"), "", P)


def test_итог():
    assert sc.summary([{"ok": True}, {"ok": False}]) == {"passed": 1, "total": 2, "score": 50}
    assert sc.summary([])["score"] == 0
