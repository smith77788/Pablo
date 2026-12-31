"""К разговору можно вернуться позже, а не держать его в голове.

Ответить прямо сейчас часто нельзя: у человека ночь, нет цены, ждём поставку.
Разговор при этом терялся — вернуться к нему было нечем, кроме памяти
оператора. Срок теперь ложится в карточку клиента УЖЕ СУЩЕСТВУЮЩЕЙ дверью, и
напоминание присылает тот же цикл, что и по сделкам.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")


def _fn(name: str, span: int = 2000) -> str:
    i = JS.index(name)
    return JS[i:i + span]


def test_кнопка_есть_только_при_карточке_клиента():
    # Напоминание ключуется по контакту: без карточки ставить его некуда, и
    # кнопка была бы ложью. Там разговор предлагает ЗАВЕСТИ карточку.
    # Имя у куска своё (`area`, не `body`): ниже `body` — это тело функции
    # целиком, и сторож отрицательных проверок в окне фиксированной длины
    # (tests/test_no_silently_disabled_guards.py) иначе читает два разных
    # среза как один. Здесь проверки только положительные — окна достаточно.
    i = JS.index("const cid = d.contact_id || t.contact_id;")
    area = JS[i:i + 1400]
    assert "inboxRemindLater(" in area
    assert area.index("inboxRemindLater(") < area.index("inboxMakeContact("), \
        "кнопка возврата должна стоять в ветке с карточкой"


def test_сроки_считаются_по_часам_владельца():
    body = _fn("function _ibLaterAt(")
    assert "setHours(9, 0, 0, 0)" in body, "«завтра утром» — это 9 утра у владельца"
    assert "getTimezoneOffset" not in body, "часы берём у устройства, а не вычитаем вручную"
    assert "toISOString" in _fn("async function inboxRemindLater("), \
        "сервер должен получить момент со смещением, а не голую дату"


def test_неизвестный_пресет_не_ставит_ничего():
    body = _fn("function _ibLaterAt(")
    assert "else return null;" in body
    call = _fn("async function inboxRemindLater(")
    assert "if (!at) return;" in call


def test_отправка_идёт_уже_существующей_дверью():
    body = _fn("async function inboxRemindLater(")
    assert "'/api/miniapp/uch/contacts/' + encodeURIComponent(cid) + '/crm/reminder'" in body
    assert "method: 'POST'" in body
    assert "remind_at" in body and "text:" in body


def test_отказ_говорит_словами():
    body = _fn("async function inboxRemindLater(")
    assert "errRu(e, 'Напоминание не поставлено')" in body


def test_поставленный_срок_видно_там_же_где_ставили():
    body = _fn("async function inboxRemindLater(")
    assert "openInboxThread(idx)" in body, "переписка должна перечитаться"
    # Срок печатает строка карточки, которая уже умеет показывать ⏰.
    assert "crm.next_reminder_at" in JS


def test_пресеты_названы_по_русски_и_их_немного():
    body = _fn("function _ibLaterOptions(")
    for word in ("Через 2 часа", "Завтра утром", "Через 3 дня", "Через неделю"):
        assert word in body, word
    assert body.count("value:") == 4, "больше четырёх сроков — это уже выбор даты"


def test_дверь_карточки_на_месте():
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "POST /api/miniapp/uch/contacts/{contact_id}/crm/reminder" in snap


def test_цикл_напоминаний_знает_про_карточки_клиентов():
    src = (ROOT / "services" / "crm_reminders.py").read_text("utf-8")
    assert "contact_crm" in src, "иначе поставленный срок никому не придёт"
