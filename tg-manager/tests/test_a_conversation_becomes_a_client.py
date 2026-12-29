"""Из разговора можно завести клиента, не выходя из переписки.

Написал покупатель, оператор прочитал — и дальше тупик: ни карточки, ни
воронки, ни обещаний, ни напоминаний, потому что всё это ключуется по
``unified_contacts.id``. Завести человека можно было только руками в хабе
контактов, по id, которого в разговоре не видно (docs/INTENT.md, пункты 2, 8, 9).
"""
from pathlib import Path

from tests.miniapp_source import api_function, api_routes

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text(encoding="utf-8")


def _js(name: str) -> str:
    i = SCREEN.index("function " + name + "(")
    return SCREEN[i:SCREEN.index("\n}", i)]


def test_дверь_есть_и_она_пишущая():
    assert "/api/miniapp/inbox/{peer_user_id}/contact" in api_routes()


def test_ручка_берёт_имя_из_переписки_а_не_из_тела_запроса():
    src = api_function("inbox_make_contact")
    assert "_ui.get_thread(pool, uid, pid" in src, "имя и ник читает сервер"
    assert "request.json" not in src, "переписка — данные, телу запроса верить нечему"
    assert "ensure_contact_by_telegram_id(" in src, "запись одной общей дверью"
    assert 'log.exception("inbox_make_contact uid=%s", uid)' in src, "пятисотка не молчит"


def test_вторая_карточка_не_заводится():
    src = api_function("inbox_make_contact")
    assert 'if data.get("contact_id"):' in src
    assert '"created": False' in src, "карточка уже есть — это не ошибка"


def test_чужой_собеседник_это_ошибка_запроса():
    src = api_function("inbox_make_contact")
    assert "Неверный собеседник" in src and 'return _err("Unauthorized", 401)' in src


def test_кнопка_появляется_только_без_карточки():
    assert 'id="ibMakeContact"' in SCREEN
    assert "onclick=\"inboxMakeContact(' + Number(t.peer_user_id) + ')\"" in SCREEN
    card = SCREEN.index("📇 Карточка клиента")
    make = SCREEN.index('id="ibMakeContact"')
    assert card < make and "} else {" in SCREEN[card:make], \
        "кнопка стоит в ветке «карточки нет», а не рядом с карточкой"


def test_после_успеха_открывается_карточка_а_после_сбоя_кнопка_жива():
    body = _js("inboxMakeContact")
    assert "openContactTimeline(String(cid))" in body, "успех ведёт в карточку"
    assert "'✅ Клиент заведён'" in body and "Карточка уже была" in body
    assert "btn.disabled = false" in body, "сбой сети не превращает разговор в тупик"
    assert "Не удалось завести клиента" in body
