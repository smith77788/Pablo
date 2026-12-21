"""Договорённости (services/deal_pacts): фраза в чате → условия с цитатой.

Сверяется разбор («возьму 3 штуки по 50 в пятницу»), условия из
предыдущего сообщения, отрицание, чужие источники, рубильник отправки
клиенту и то, что нажать «Верно» может только тот, кому ушло.
"""
import asyncio
from datetime import date, datetime, timedelta, timezone

from services import deal_pacts as dp

FRI = date(2026, 12, 18)          # пятница
SAT = date(2026, 12, 19)          # суббота


def _chat(rows, source="vault"):
    t0 = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)
    return [{"direction": d, "text": t, "source": source,
             "at": (t0 + timedelta(minutes=i)).isoformat()} for i, (d, t) in enumerate(rows)]


def test_one_phrase_becomes_terms():
    found = dp.detect(_chat([("in", "Возьму 3 штуки по 50$ в пятницу")]), SAT)
    assert len(found) == 1
    p = found[0]
    assert p["qty"] == 3 and p["unit_cents"] == 5000 and p["total_cents"] == 15000
    assert p["currency"] == "USD" and p["due"] == date(2026, 12, 25) and p["who"] == "client"
    assert dp.summary(p) == "3 шт × 50 USD = 150 USD к 25.12"


def test_terms_from_offer_then_short_yes():
    found = dp.detect(_chat([("out", "Могу 2 коробки по 1 200 ₽, привезу завтра"),
                             ("in", "Давайте")]), SAT)
    assert len(found) == 1
    p = found[0]
    assert p["qty"] == 2 and p["total_cents"] == 240000 and p["currency"] == "RUB"
    assert p["due"] == date(2026, 12, 20)
    assert "→" in p["quote"] and "Давайте" in p["quote"]


def test_refusal_is_not_an_agreement():
    assert dp.detect(_chat([("out", "3 шт по 50"), ("in", "Не возьму, дорого")]), SAT) == []


def test_agreement_without_terms_is_not_a_deal():
    assert dp.detect(_chat([("in", "Давайте, договорились")]), SAT) == []


def test_fleet_replies_are_not_read():
    assert dp.detect(_chat([("in", "Беру 3 шт по 50")], source="fleet"), SAT) == []


def test_due_parsing():
    assert dp.due_from("к пятнице", FRI) == date(2026, 12, 25)   # следующая, не сегодня
    assert dp.due_from("до 05.01", SAT) == date(2027, 1, 5)
    assert dp.due_from("через 3 дня", SAT) == date(2026, 12, 22)
    assert dp.due_from("когда удобно", SAT) is None


def test_za_quantity_is_not_a_total():
    assert "total_cents" not in dp.terms("Беру за 3 штуки", SAT)


def test_client_message_escapes_quote():
    p = {"qty": 1, "unit_cents": 100, "currency": "USD", "quote": "<b>беру</b>"}
    assert "&lt;b&gt;" in dp.client_text(p)


def test_send_is_off_by_default(monkeypatch):
    monkeypatch.delenv("DEAL_PACT_SEND_ENABLED", raising=False)
    assert dp.send_enabled() is False
    with_raise = None
    try:
        asyncio.run(dp.send_to_client(None, None, 1, "00000000-0000-0000-0000-000000000000", 1))
    except PermissionError as e:
        with_raise = e
    assert with_raise is not None
    monkeypatch.setenv("DEAL_PACT_SEND_ENABLED", "1")
    assert dp.send_enabled() is True


class _ButtonPool:
    def __init__(self):
        self.args = None

    async def fetchrow(self, q, *a):
        self.args = (q, a)
        return None                     # чужой токен / не тот бот / не тот клиент


def test_only_the_recipient_under_the_same_bot_can_confirm():
    pool = _ButtonPool()
    asyncio.run(dp.on_client_button(pool, None, "tok", 5, 100, "dp:abcdefgh:y"))
    q, a = pool.args
    assert "sent_bot_id = $2" in q and "peer_user_id = $3" in q and "status = 'sent'" in q
    assert a[:4] == ("abcdefgh", 5, 100, "agreed")
    # Мусор в данных кнопки не доходит до базы.
    pool2 = _ButtonPool()
    asyncio.run(dp.on_client_button(pool2, None, "tok", 5, 100, "dp:'; drop:y"))
    assert pool2.args is None


# ── Представитель предлагает сам (offer_from_persona) ───────────────────────

_PRODUCT = {"id": 7, "name": "Коробка", "price_cents": 5000, "currency": "USD"}


def test_rules_floor_is_price_minus_max_discount():
    assert dp.within_rules({"qty": 3, "unit_cents": 4500, "currency": "USD"}, _PRODUCT, 10)[0]
    assert not dp.within_rules({"qty": 3, "unit_cents": 4400}, _PRODUCT, 10)[0]
    # Без скидки минимум — сам прайс.
    assert not dp.within_rules({"qty": 3, "unit_cents": 4900}, _PRODUCT, 0)[0]
    assert dp.within_rules({"qty": 3, "total_cents": 15000}, _PRODUCT, 0)[0]


def test_rules_refuse_what_cannot_be_checked():
    assert not dp.within_rules({"unit_cents": 5000}, None, 10)[0]            # товар не найден
    assert not dp.within_rules({"total_cents": 9000}, _PRODUCT, 10)[0]       # сумма без количества
    assert not dp.within_rules({"qty": 1, "unit_cents": 5000, "currency": "EUR"}, _PRODUCT, 10)[0]
    assert dp.within_rules({"qty": 3, "due": SAT}, None, 10)[0]              # без цены: по прайсу


def test_history_becomes_bot_messages():
    msgs = dp.history_msgs('[{"role": "user", "content": "привет"}, '
                           '{"role": "assistant", "content": "здравствуйте"}, {"role": "system"}]')
    assert [(m["direction"], m["source"]) for m in msgs] == [("in", "bot"), ("out", "bot")]


class _OfferPool:
    def __init__(self, history):
        self.history, self.inserted, self.updates = history, None, []

    async def fetchval(self, q, *a):
        if "bot_sales_dialogs" in q:
            return self.history
        if "unified_contacts" in q:
            return "00000000-0000-0000-0000-000000000001"
        return None

    async def fetchrow(self, q, *a):
        assert "INSERT INTO deal_pacts" in q and "'sent'" in q
        self.inserted = a
        return {"id": 1, "owner_id": a[0], "contact_id": a[1], "peer_user_id": a[2], "quote": a[3],
                "qty": a[4], "unit_cents": a[5], "total_cents": a[6], "currency": a[7],
                "due_date": a[8], "token": a[9], "status": "sent"}

    async def execute(self, q, *a):
        self.updates.append(q)


def _offer(monkeypatch, history, *, persona_on=True, flag="1", sent=True):
    import json
    from services import bot_api, bot_sales_persona, crm_promises

    monkeypatch.setenv("DEAL_PACT_SEND_ENABLED", flag)
    calls = []

    async def send(http, token, chat_id, text, reply_markup=None):
        calls.append((chat_id, text, reply_markup))
        return sent, None

    async def products(pool, pid, active_only=False):
        return [_PRODUCT]

    async def tz(pool, owner_id):
        return timezone.utc

    monkeypatch.setattr(bot_api, "send_message", send)
    monkeypatch.setattr(bot_sales_persona, "list_products", products)
    monkeypatch.setattr(crm_promises, "owner_tz", tz)
    pool = _OfferPool(json.dumps([{"role": r, "content": c} for r, c in history]))
    persona = {"id": 3, "pact_autopropose_enabled": persona_on, "discount_max_percent": 10}
    res = asyncio.run(dp.offer_from_persona(pool, None, "tok", 5, 9, 100, persona))
    return res, pool, calls


def test_rep_proposes_terms_within_owner_rules(monkeypatch):
    res, pool, calls = _offer(monkeypatch, [
        ("user", "Сколько стоит коробка?"), ("assistant", "Коробка 50$, могу 3 шт по 46$"),
        ("user", "Давайте, беру 3 коробки по 46$")])
    assert res and res["summary"].startswith("3 шт")
    assert pool.inserted[4:6] == (3, 4600)
    (chat_id, text, kb), = calls
    assert chat_id == 100 and "Всё верно?" in text
    assert kb["inline_keyboard"][0][0]["callback_data"].endswith(":y")


def test_rep_stays_quiet_below_floor_or_when_off(monkeypatch):
    low = [("assistant", "Коробка 50$"), ("user", "Беру 3 коробки по 40$")]
    res, pool, calls = _offer(monkeypatch, low)
    assert res is None and pool.inserted is None and calls == []
    ok = [("user", "Беру 3 коробки по 50$")]
    for kw in ({"persona_on": False}, {"flag": ""}):
        res, pool, calls = _offer(monkeypatch, ok, **kw)
        assert res is None and calls == []
    # Согласие было раньше, а последнее сообщение — о другом: не повторяем.
    res, pool, calls = _offer(monkeypatch, ok + [("assistant", "Отлично"), ("user", "А доставка?")])
    assert res is None and calls == []


def test_failed_send_returns_pact_to_owner(monkeypatch):
    res, pool, calls = _offer(monkeypatch, [("user", "Беру 3 коробки по 50$")], sent=False)
    assert res is None and any("status = 'proposed'" in q for q in pool.updates)


def test_client_yes_on_rep_offer_makes_promises(monkeypatch):
    from services import bot_api, crm_promises, sales_desk
    added = []

    class Pool:
        async def fetchrow(self, q, *a):
            return {"id": 1, "owner_id": 9, "contact_id": "c", "qty": 3, "unit_cents": 5000,
                    "total_cents": 15000, "currency": "USD", "due_date": None, "quote": "беру",
                    "owner_confirmed_at": None}

    async def add(pool, owner_id, contact_id, who, text, due_at, quote=None):
        added.append((who, text))

    async def tz(pool, owner_id):
        return timezone.utc

    async def nothing(*a, **k):
        return True, None

    monkeypatch.setattr(crm_promises, "add", add)
    monkeypatch.setattr(crm_promises, "owner_tz", tz)
    monkeypatch.setattr(bot_api, "send_message", nothing)
    monkeypatch.setattr(sales_desk, "notify_staff", nothing)
    asyncio.run(dp.on_client_button(Pool(), None, "tok", 5, 100, "dp:abcdefgh:y"))
    assert [w for w, _ in added] == ["us", "client"]


def test_auto_responder_offers_pact_after_plain_reply():
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "services", "auto_responder.py"), encoding="utf-8").read()
    i = src.index("await _pact_offer(")
    guard = src[src.rindex("\n", 0, i - 30):i]
    assert "handoff" in guard and "order_confirmed" in guard
