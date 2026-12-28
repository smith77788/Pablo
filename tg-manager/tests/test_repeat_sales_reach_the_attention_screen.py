"""Клиент, которому по его же ритму пора купить снова, виден в приложении.

Расчёт повторных продаж в продукте есть давно (services/crm_repeat), но жил
он только в утреннем плане бота: владелец, открывший приложение, о нём не
узнавал вовсе. Карточка — напоминание ВЛАДЕЛЬЦУ: клиенту отсюда ничего не
уходит, и это сказано прямо в тексте.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "services" / "mini_app_dashboard.py"
SCREEN = ROOT / "mini_app" / "screens" / "dashboard.js"


def test_карточка_повторных_покупок_не_обещает_рассылку():
    src = SRC.read_text(encoding="utf-8")
    assert "repeat_due" in src
    # Тот же расчёт, что в утреннем плане бота, а не свой.
    assert "crm_repeat.scan" in src
    assert "никому не уходит" in src, "карточка не должна выглядеть как рассылка"
    assert '"screen": "contacts"' in src
    body = SCREEN.read_text(encoding="utf-8")
    assert "contacts: () =>" in body and "openContacts" in body


def test_ушедшие_клиенты_в_карточку_не_попадают():
    """«Пора повторить» и «ушёл» — разные состояния: карточка только про первое."""
    src = SRC.read_text(encoding="utf-8")
    block = src.split("_blk11", 1)[1].split("def _collector", 1)[0]
    assert 'found.get("due")' in block
    assert "comeback" not in block, "повод вернуть ушедшего — отдельная история"


def test_карточки_внимания_разделены_на_деньги_и_технику():
    body = SCREEN.read_text(encoding="utf-8")
    # Пока карточки шли одной кучей, «ждут ответа» терялось между мёртвым
    # прокси и карантином аккаунта.
    assert "Деньги и клиенты" in body and "Техника" in body
    assert "'inbox_waiting', 'deals_stale', 'repeat_due'" in body
    # Одна группа — заголовков нет: они делали бы вид, что есть вторая.
    assert "!parts[0].length || !parts[1].length" in body
    # Пустое состояние больше не перечисляет только технику.
    assert "Никто не ждёт ответа дольше суток" in body
