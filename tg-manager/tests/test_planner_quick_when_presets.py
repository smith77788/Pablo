"""Планировщик: быстрые пресеты времени в форме. datetime-local на телефоне
набирать муторно, а рассылки/операции чаще всего ставят «через час», «на
вечер», «на завтра утром» или «через неделю». Теперь под полем времени есть
чипы, которые дёргают plQuickWhen() и заполняют то же поле #plWhen локальным
временем устройства — ничего не отправляя сами.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PL = (ROOT / "mini_app/screens/planner.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", PL)
    assert m, name
    return m.group(0)


def test_form_has_quick_when_chips():
    body = _fn("_plForm")
    assert "preset-row" in body
    for kind in ("'h1'", "'eve'", "'tom'", "'week'"):
        assert "plQuickWhen(" + kind + ")" in body


def test_quick_when_fills_the_time_field():
    body = _fn("plQuickWhen")
    # заполняет именно поле времени, локальным временем устройства
    assert "getElementById('plWhen')" in body
    assert "toLocalInput(" in body
    # все четыре ветки присутствуют
    for kind in ("'h1'", "'eve'", "'tom'", "'week'"):
        assert kind in body
    # вечерний пресет не уходит в прошлое
    assert "d.setDate(d.getDate() + 1)" in body
