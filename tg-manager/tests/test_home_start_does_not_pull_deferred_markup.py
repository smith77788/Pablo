"""Старт главной не должен будить всю отложенную разметку.

Ленивая страница (services/miniapp_lazy.py) понимает запрос по ВСЕМУ
документу со словом из отложенной разметки (например «onclick») как «нужна
вся отложенная разметка» и тянет её синхронно, кусок за куском. 14.12.2026
так делал `renderFrequent` — один `document.querySelectorAll('#s-home …
[onclick]')` на старте стоил восьми синхронных запросов, и главный экран на
мобильной сети (Slow 4G, средний телефон) готовился 7,0 с вместо 2,0 с.

Запрос внутри главной ищется от её элемента (`#s-home`): в нём отложенной
разметки нет, и подгрузчик ничего не трогает.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


def _body(name: str) -> str:
    m = re.search(r"\nfunction " + name + r"\([\s\S]*?\n}\n", HTML)
    assert m, name
    return m.group(0)


def test_render_frequent_queries_from_the_home_screen_not_the_document():
    body = _body("renderFrequent")
    assert "document.getElementById('s-home')" in body
    assert not re.search(r"document\.querySelectorAll\([^)]*onclick", body), (
        "запрос по всему документу будит всю отложенную разметку на старте")


def test_boot_functions_of_the_home_do_not_query_the_whole_document_for_onclick():
    """Тот же класс в остальных функциях старта главной."""
    boot = (ROOT / "mini_app" / "lazy_boot.txt").read_text(encoding="utf-8").split()
    names = [n for n in boot if re.fullmatch(r"[A-Za-z_$][\w$]*", n)]
    checked = 0
    for n in names:
        m = re.search(r"\n(?:async )?function " + re.escape(n) + r"\([\s\S]*?\n}\n", HTML)
        if not m:
            continue
        checked += 1
        assert not re.search(r"document\.querySelectorAll\(\s*['\"][^'\"]*\[onclick\]",
                             m.group(0)), n
    assert checked >= 20, "измеритель не нашёл функций старта — сломан он"
