"""Доска сделок знает, у кого из клиентов сейчас ночь.

Кнопка «Написать» стоит прямо на карточке, и нажатие в три ночи по часам
клиента будит его уведомлением — разбуженный клиент отписывается, а не
покупает. Пояс берём по часам его собственных входящих; про того, чьё время не
набрали, не говорим ничего.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from services import mini_app_deals_board as board

ROOT = Path(__file__).resolve().parents[1]


def _row(tg, name="Клиент"):
    return {"crm_id": 1, "contact_id": "11111111-1111-1111-1111-111111111111",
            "stage": "lead", "deal_value": 0, "currency": "USD",
            "next_reminder_at": None, "next_reminder_text": "",
            "last_interaction_at": None, "last_message_preview": "",
            "updated_at": None, "display_name": name, "first_name": "",
            "last_name": "", "username": "client", "company": "",
            "telegram_user_id": tg}


def test_номер_в_telegram_на_экран_не_уходит():
    card = board.card_payload(_row(777))
    assert "telegram_user_id" not in card, (
        "мини-апп о номере не просил, он нужен только серверу")


def test_ночь_проставляется_только_тем_чьё_время_знаем(monkeypatch):
    rows = [_row(1), _row(2), _row(0)]
    cards = [board.card_payload(r) for r in rows]

    async def fake(pool, owner_id, ids):
        assert ids == [1, 2], "безномерные в запрос попадать не должны"
        return {1: True, 2: False}

    import services.peer_night as pn
    monkeypatch.setattr(pn, "night_for", fake)
    asyncio.run(board.night_of_cards(object(), 42, rows, cards))
    assert cards[0]["night"] is True
    assert cards[1]["night"] is False
    assert "night" not in cards[2], "о неизвестном времени карточка молчит"


def test_упавший_расчёт_не_ломает_доску(monkeypatch):
    rows = [_row(1)]
    cards = [board.card_payload(r) for r in rows]

    async def boom(*a):
        raise RuntimeError("нет связи")

    import services.peer_night as pn
    monkeypatch.setattr(pn, "night_for", boom)
    asyncio.run(board.night_of_cards(object(), 42, rows, cards))
    assert "night" not in cards[0], "без ответа карточка молчит, а не врёт"


def test_без_номеров_в_базу_не_ходим(monkeypatch):
    called = []

    async def spy(*a):
        called.append(a)
        return {}

    import services.peer_night as pn
    monkeypatch.setattr(pn, "night_for", spy)
    rows = [_row(0)]
    asyncio.run(board.night_of_cards(object(), 1, rows, [board.card_payload(rows[0])]))
    assert called == []


def test_доска_и_колонка_обе_считают_ночь():
    src = (ROOT / "services" / "mini_app_deals_board.py").read_text("utf-8")
    assert src.count("await night_of_cards(") == 2, (
        "«Показать ещё» отдаёт те же карточки: колонка обязана считать ночь так же")
    assert "uc.telegram_user_id" in src
    i = src.index("async def night_of_cards")
    assert "log.warning" in src[i:i + 1600]


def test_экран_показывает_ночь_и_предупреждает_на_нажатии():
    js = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text("utf-8")
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "function _dkNightHtml(c)" in js and "_dkNightHtml(c)" in js
    assert "c.night === undefined" in js, "о неизвестном времени экран молчит"
    assert "!c.night) return ''" in js, "«день» — шум: владелец и так пишет днём"
    # Палец быстрее глаза: предупреждение на нажатии есть, запрета нет.
    assert "function dkWrite(nick, night)" in js
    assert "У клиента сейчас ночь" in js
    i = js.index("У клиента сейчас ночь")
    assert "return" not in js[i:i + 80], (
        "запрещать владельцу писать своему клиенту мы не вправе")
    assert "у клиента ночь" in js, "кнопка должна называть это и для читалки"
    # Монолит index.html только худеет: метка живёт в модуле.
    assert "_dkNightHtml" not in html
