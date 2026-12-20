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
