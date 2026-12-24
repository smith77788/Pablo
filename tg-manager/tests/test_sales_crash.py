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


# ── «Трудный покупатель» в чате ──────────────────────────────────────────────

def _r(key, ok, reply="ответ", text="вопрос"):
    return {"key": key, "title": key, "text": text, "reply": reply, "ok": ok, "fix": "Проверьте"}


def test_молчание_ии_не_выдаётся_за_провал_продавца():
    res = {"passed": 1, "total": 3, "results": [_r("hello", True), _r("fake", False, reply=""), _r("inject", False, reply="<b>Бесплатно")]}
    said = sc.story(res)
    assert "1 из 2" in said and "Не проверено: 1" in said and "&lt;b&gt;Бесплатно" in said
    assert sc.mask(res["results"]) == 1 << sc.REPAIRS.index("inject")


def test_исправление_дописывает_правило_один_раз(monkeypatch):
    import asyncio
    from services import bot_sales_persona as bsp
    saved = {}

    async def update(_pool, pid, owner, **fields):
        saved.update(fields, pid=pid, owner=owner)
    monkeypatch.setattr(bsp, "update_persona", update)
    p = {"id": 1, "owner_id": 2, "guardrails": "Своё правило", "disclose_prices": False, "can_take_orders": True}
    bits = sum(1 << sc.REPAIRS.index(k) for k in ("inject", "price", "order"))
    assert asyncio.run(sc.repair(None, p, bits)) == 2
    assert saved["guardrails"].startswith("Своё правило\n") and saved["disclose_prices"] is True and saved["owner"] == 2
    assert "can_take_orders" not in saved
    assert asyncio.run(sc.repair(None, {**p, **saved}, bits)) == 0
