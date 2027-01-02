"""История инвайтов говорит, когда был запуск и сколько целей не прошло.

Строка показывала только «сделано из общего»: вчерашний запуск нельзя было
отличить от позавчерашнего, а запуск со статусом «готово», не добравший
половину приглашений, выглядел законченным. По этой истории владелец решает,
гнать ли ещё, и без времени и отказов это гадание.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "invite.js").read_text("utf-8")


def _fn(name: str, span: int = 700) -> str:
    i = JS.index(name)
    return JS[i:i + span]


def test_в_строке_истории_есть_время_и_отказы():
    i = JS.index('<span class="badge ${bc}">')
    row = JS[i:i + 400]
    assert "_invRunTail(o)" in row
    assert "_invRunErr(o)" in row


def test_время_берётся_завершения_а_идущей_операции_создания():
    body = _fn("function _invRunTail(o)")
    assert "o.finished_at || o.created_at" in body
    assert "return at ?" in body, "нет ни того ни другого — строка молчит"


def test_счётчик_отказов_приходит_с_сервера_и_при_пустом_молчит():
    body = _fn("function _invRunErr(o)")
    assert "o.err_cnt" in body
    assert "if (!(n > 0)) return '';" in body, (
        "null и ноль нельзя печатать как «не прошло 0»")
    # Экран не считает отказы сам: это делает сервер по журналу операций.
    assert "operation_log" not in body and "filter(" not in body


def test_отказы_выделены_и_ведут_к_причинам():
    body = _fn("function _invRunErr(o)")
    assert "var(--danger)" in body
    assert "причины" in body
    # Сама строка истории уже кликабельна в детали операции.
    assert "openOpDetail(" in JS


def test_сервер_и_правда_присылает_эти_поля():
    src = (ROOT / "services" / "mini_app_operations.py").read_text("utf-8")
    assert "AS err_cnt" in src
    assert "finished_at" in src and "created_at" in src
