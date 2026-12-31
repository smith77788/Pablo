"""Кому писать нечем — не число, а имена.

«Ещё 3 не писали боту» владельцу не помогает: догонять этих троих придётся
руками из своего Telegram, а для этого нужно знать, КТО они. Теперь
предпросмотр отправки называет их по именам (docs/INTENT.md, пункт 8).
"""
from pathlib import Path

from services.crm_wish_notify import NAMES_SHOWN, who_is_unreachable

ROOT = Path(__file__).resolve().parents[1]
NOTIFY = (ROOT / "services" / "crm_wish_notify.py").read_text(encoding="utf-8")
CLIENTS = (ROOT / "mini_app" / "screens" / "crm_clients.js").read_text(encoding="utf-8")


def test_называются_только_те_кому_писать_нечем():
    rows = [{"bot_id": 7, "first_name": "Анна"},
            {"bot_id": None, "first_name": "Иван", "username": "@ivan"},
            {"bot_id": None, "username": "pete"},
            {"bot_id": None, "first_name": ""}]
    out = who_is_unreachable(rows)
    assert "Анна" not in out, "ей написать есть чем — она в списке получателей"
    assert out == "Иван (@ivan), @pete, без имени"


def test_длинный_список_обрывается_честно():
    rows = [{"bot_id": None, "first_name": c} for c in "ABCDEFG"]
    out = who_is_unreachable(rows)
    assert out.endswith(" и ещё 2"), out
    assert out.count(",") == NAMES_SHOWN - 1
    # Пустой список — пустая строка, а не «и ещё 0».
    assert who_is_unreachable([]) == ""
    assert who_is_unreachable([{"bot_id": 1}]) == ""


def test_имена_доезжают_до_экрана():
    assert '"unreachable_who": who_is_unreachable(rows)' in NOTIFY
    assert "p.unreachable_who" in CLIENTS
    # Имя — слово человека, то есть данные; в заголовок окна оно идёт через
    # askPrompt, который экранирует заголовок сам (esc(title)).
    assert "askPrompt('Сообщение для ' + p.recipients" in CLIENTS
    # Ноль получателей тоже называет людей, а не прежнее общее «не писали боту».
    assert "'Писать нечем: ' + (p.unreachable_who" in CLIENTS
