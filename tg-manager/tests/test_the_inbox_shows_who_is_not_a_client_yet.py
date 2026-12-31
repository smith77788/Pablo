"""«Без карточки» — отбор, а не разглядывание списка.

Новые покупатели приходят потоком, и в списке разговоров они ничем не
отличались от давних клиентов: чтобы найти незаведённых, оператор открывал
разговоры подряд. А карточка решает всё остальное — воронка, обещания и
напоминания ключуются по ней (docs/INTENT.md, пункты 2, 8, 9).
"""
from pathlib import Path

from services.unified_inbox import without_card
from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text(encoding="utf-8")
SRC = (ROOT / "services" / "unified_inbox.py").read_text(encoding="utf-8")

THREADS = [{"peer_user_id": 1, "contact_id": "c-1"},
           {"peer_user_id": 2, "contact_id": None},
           {"peer_user_id": 3},
           {"peer_user_id": 4, "contact_id": ""}]


def test_отбор_чистый_и_берёт_только_незаведённых():
    assert [t["peer_user_id"] for t in without_card(THREADS)] == [2, 3, 4]
    assert without_card([]) == []
    # Исходный список не трогаем: его же считает шапка.
    assert len(THREADS) == 4


def test_список_отбирает_сервер_и_называет_число():
    i = SRC.index("async def list_threads(")
    body = SRC[i:SRC.index("async def _none(", i)]
    # Подпись растёт: срез отложенных добавил свой параметр после `unknown`.
    assert "unknown: bool = False," in body
    assert "picked = without_card(picked)" in body, "отбор по всем разговорам, не по странице"
    assert '"unknown": no_card,' in body
    assert '"no_card": len(without_card(' in body, "число для чипа считает сервер"
    # Число считается в том же срезе, что и вкладка: под «Ждут ответа» —
    # по ждущим, иначе чип звал бы заводить отвеченных.
    count = body[body.index('"no_card": len('):]
    assert "if only_waiting" in count[:260] and "else all_threads" in count[:260]


def test_ручка_передаёт_отбор_всегда_и_на_одном_месте():
    src = api_function("inbox_list")
    assert 'unknown=request.query.get("unknown")' in src
    assert 'in ("1", "true", "yes")' in src


def test_чип_и_пустой_экран_честны():
    assert "'&unknown=' + (_ibNoCard ? '1' : '0')" in SCREEN
    assert SCREEN.count("'&unknown=' + (_ibNoCard ? '1' : '0')") == 3, \
        "список, догрузка и поиск спрашивают одинаково"
    assert "📇 Без карточки · ' + num(d.no_card || 0)" in SCREEN
    assert "Number(d.no_card) > 0 || _ibNoCard" in SCREEN, \
        "чип, отбирающий ноль, выглядит сломанным"
    assert "Все собеседники уже в CRM" in SCREEN
    assert "fn: 'inboxNoCard(false)'" in SCREEN, "из отбора есть выход"


def test_повторное_нажатие_снимает_отбор():
    i = SCREEN.index("function inboxNoCard(")
    body = SCREEN[i:SCREEN.index("\n}", i)]
    assert "if (next === _ibNoCard) return;" in body
    assert "return openInbox();" in body, "отбор — это новое чтение"
