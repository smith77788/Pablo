"""Тест-чат объясняет, откуда взялся ответ."""
import asyncio

from services import bot_sales_persona as bsp
from services import sales_why as sw

P = {"id": 1, "owner_id": 2, "currency": "UAH", "handoff_topics": "discount",
     "handoff_message": "Зову человека"}


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


def _stub(monkeypatch, faqs=(), products=(), reply="Есть латте за 60 UAH", meta=None):
    async def lst(*a, **k):
        return []

    monkeypatch.setattr(bsp, "list_faq", lambda *a, **k: _ret(list(faqs)))
    monkeypatch.setattr(bsp, "list_products", lambda *a, **k: _ret(list(products)))
    for n in ("list_examples", "list_delivery", "list_promos"):
        monkeypatch.setattr(bsp, n, lst)
    monkeypatch.setattr(bsp, "load_posts_knowledge", lambda *a, **k: _ret(""))

    from services import ai_gateway
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)

    async def gen(persona, products, dialog, text, *a):
        dialog["_ai_meta"] = meta or {"model": "m1"}
        return reply
    monkeypatch.setattr(bsp, "generate_reply", gen)


async def _ret(v):
    return v


def test_тема_владельца_без_ии(monkeypatch):
    _stub(monkeypatch)
    r = run(sw.explain(None, P, "а скидку дадите?", []))
    assert r["reply"] == "Зову человека" and "Скидки и торг" in r["why"][0]


def test_шаблон_без_ии(monkeypatch):
    _stub(monkeypatch)
    r = run(sw.explain(None, P, "привет", []))
    assert any("Без ИИ" in w for w in r["why"])


def test_ответ_ии_с_прайсом_и_подсказкой(monkeypatch):
    _stub(monkeypatch, products=[{"name": "Латте", "price_cents": 6000, "is_active": True}])
    r = run(sw.explain(None, P, "что есть из кофе с молоком?", []))
    assert any("Ответил ИИ (m1)" in w for w in r["why"])
    assert any("Латте" in w for w in r["why"])


def test_строки_проверки_цен():
    assert "исправить" in " ".join(sw.ai_lines({"guard": "price", "guard_detail": "5500"}, P))
    assert "запасной" in " ".join(sw.ai_lines({"guard": "price", "blocked": True}, P))
    assert "не ответил" in sw.ai_lines({"ai_down": "error"}, P)[0]


def test_короткий_номер_после_просьбы_о_телефоне(monkeypatch):
    # Живая проверка 24.12.2026: «911» после «уточните телефон» — переспрос без ИИ.
    _stub(monkeypatch, reply="не должен звать модель")
    hist = [{"role": "assistant", "content": "Пришлите, пожалуйста, номер телефона"}]
    r = run(sw.explain(None, P, "911", hist))
    assert r["reply"].startswith("Похоже, в номере опечатка")
    assert any("Номер с ошибкой" in w for w in r["why"])


def test_длинный_неверный_номер(monkeypatch):
    _stub(monkeypatch, reply="не должен звать модель")
    r = run(sw.explain(None, P, "704938385950", []))
    assert r["reply"].startswith("Похоже, в номере опечатка")


def test_цифры_без_просьбы_о_телефоне_идут_в_ии(monkeypatch):
    _stub(monkeypatch)
    r = run(sw.explain(None, P, "911", [{"role": "assistant", "content": "Какой цвет?"}]))
    assert r["reply"] == "Есть латте за 60 UAH"


def test_обещание_позвать_человека_отмечено(monkeypatch):
    _stub(monkeypatch, reply="Оператор уже спешит к вам в чат")
    r = run(sw.explain(None, P, "у вас есть доставка?", []))
    assert any("обещание позвать человека" in w for w in r["why"])

def test_privacy_refusal_does_not_claim_used_knowledge(monkeypatch):
    from services import ai_gateway
    _stub(monkeypatch, products=[{"name": "Секрет", "price_cents": 100}],
          meta={"ai_down": "privacy", "privacy_blocked": True})
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    # Локальный контур (решение владельца 28.12 можно вернуть одной точкой).
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", False)
    def forbidden(*a, **k):
        raise AssertionError("private knowledge prompt must not be built")
    monkeypatch.setattr(bsp, "load_posts_knowledge", forbidden)
    monkeypatch.setattr(bsp, "list_examples", forbidden)
    r = run(sw.explain(None, P, "есть Секрет?", []))
    assert len(r["why"]) == 1 and "Локальная модель" in r["why"][0]
    assert "В базе знаний нет ответа" not in r["why"][0]
