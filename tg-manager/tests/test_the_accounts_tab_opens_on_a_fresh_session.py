"""Вкладка «Аккаунты» обязана открываться при ПЕРВОЙ загрузке.

Найдено живым прогоном в Chromium 13.12.2026
(`deploy/scripts/check_fleet_tools.mjs`): страница падала с
`Cannot read properties of null (reading 'query')`, и `#accList` навсегда
оставался спиннером — то есть весь раздел аккаунтов не открывался.

Причина — сравнение прошлого среза в `_accLoadFirst`:

    const same = last?.session === session && last.query === query;

На первой загрузке `last === null`, а сессии ещё нет: первое сравнение
превращалось в `undefined === undefined`, то есть в ПРАВДУ, и второе читало
`.query` у null. Опциональная цепочка защищает только своё звено — следующее
обращение к тому же объекту она не прикрывает, и именно это здесь и стоило
экрана.

Тест прогоняет само условие из исходника в node с теми же значениями, а не
проверяет его текст: переписать условие иначе можно, уронить экран — нет.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "mini_app" / "screens" / "accounts_list.js"


def _same_line() -> str:
    for line in _SRC.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("const same ="):
            return line.strip()
    raise AssertionError("в accounts_list.js больше нет сравнения прошлого среза")


def test_the_guard_does_not_read_a_field_of_nothing():
    line = _same_line()
    assert "last.query" not in line or "!!last &&" in line or "last &&" in line, (
        "сравнение снова читает поле у объекта, которого может не быть")


@pytest.mark.skipif(not shutil.which("node"), reason="нет node")
def test_a_first_load_without_a_session_is_not_a_crash():
    js = """
    function sameOf(last, session, query) { %s; return same; }
    const out = [];
    for (const [last, session] of [[null, undefined], [null, ''], [null, 'tok']]) {
      try { out.push({same: sameOf(last, session, 'q')}); }
      catch (e) { out.push({error: String(e.message || e)}); }
    }
    console.log(JSON.stringify(out));
    """ % _same_line().rstrip(";")
    res = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    got = json.loads(res.stdout.strip().splitlines()[-1])
    for case in got:
        assert "error" not in case, (
            "первая загрузка без сессии роняет экран аккаунтов: " + case["error"])
        assert case["same"] is False, (
            "первая загрузка принимается за повтор прошлого среза")


def test_the_browser_check_still_guards_this_screen():
    """Нашёл это не статический тест, а живой прогон — он обязан остаться."""
    script = Path(__file__).resolve().parents[1] / "deploy" / "scripts" / "check_fleet_tools.mjs"
    body = script.read_text(encoding="utf-8")
    assert "#accList table.fx-table" in body
    assert re.search(r"errors\s*\.?\s*(push|slice)", body), (
        "живая проверка перестала собирать ошибки страницы")
