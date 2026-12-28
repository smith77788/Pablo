"""За пятидесятой строкой тоже есть список.

Экраны обещаний и желаний отдавали первые 50 строк и писали «показаны
первые 50 — закройте лишние». Владелец с двумя сотнями обещаний хвоста не
видел вовсе: ни страницы, ни догрузки — только совет закрыть то, что он как
раз и не видит (docs/INTENT.md, пункт 8).

Страница, а не «догрузить всё»: срочное стоит в начале списка, к нему и надо
возвращаться.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_promises.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")

from services.mini_app_promises import MAX_OFFSET, _offset


class _Req:
    def __init__(self, value):
        self.query = {"offset": value} if value is not None else {}


@pytest.mark.parametrize("given,want", [
    (None, 0), ("", 0), ("0", 0), ("50", 50),
    ("-1", 0), ("-100000", 0),          # назад за начало списка нельзя
    ("1e9", 0), ("abc", 0), ("50; DROP", 0),   # не число — ноль, а не SQL
    (str(MAX_OFFSET + 1000), MAX_OFFSET),      # дальше листать нечего
])
def test_смещение_обрезается_до_числа(given, want):
    assert _offset(_Req(given)) == want


def test_смещение_уходит_в_запрос_обоих_списков():
    assert API.count("offset = _offset(request)") == 2
    assert API.count("OFFSET {offset}") == 2
    # Порядок строк должен быть однозначным, иначе соседние страницы покажут
    # одну и ту же строку дважды, а другую не покажут вовсе.
    assert "w.notify DESC, w.updated_at DESC, w.id" in API
    assert "p.due_at NULLS LAST, p.id" in API
    # Экран узнаёт, куда идти дальше, от сервера, а не считает сам.
    assert API.count('"next_offset": offset + SHOW') == 2
    assert '"next_offset": offset + SHOW if len(rows) > SHOW else None' in API


def test_листалка_честно_называет_место_в_списке():
    i = SCREEN.index("function _prPager(")
    body = SCREEN[i:i + 1200]
    assert "'Показаны ' + num(off + 1) + '–' + num(off + n)" in body
    assert "' — это конец списка'" in body
    assert "← Назад" in body and "Ещё ' + num(d.show) + ' →" in body
    # На первой странице назад вести некуда.
    assert "off > 0" in body
    assert "promisesPage" in SCREEN and "wishesPage" in SCREEN


def test_смена_отбора_возвращает_в_начало():
    # Иначе отбор применится к третьей странице и покажется пустым.
    for fn in ("promisesToday", "promisesWho", "wishesWaiting", "promisesTab"):
        i = SCREEN.index("function " + fn + "(")
        assert "_PR_OFF = 0" in SCREEN[i:i + 400] or "_WSH_OFF = 0" in SCREEN[i:i + 400], fn
    # Совет «закройте лишние» убран: он относился к строкам, которых не видно.
    assert "закройте лишние" not in SCREEN
