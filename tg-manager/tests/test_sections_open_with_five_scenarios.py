"""«Разделы» открываются пятью главными сценариями, а не каталогом.

Аудит 14.12.2026, пункт 5: 213 экранов без ядра. Экран «Разделы» показывает
пять сценариев роста и заработка на своих ботах и каналах
(screens/more_focus.js), а 60+ плиток каталога — за кнопкой «Все разделы».
Каталог не удалён: его видят поиск, боковое меню и переход по ключу раздела.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "mini_app"
HTML = (APP / "index.html").read_text(encoding="utf-8")
FOCUS = (APP / "screens" / "more_focus.js").read_text(encoding="utf-8")
KIT = (APP / "ui_kit.css").read_text(encoding="utf-8")
ALL_JS = HTML + "".join(p.read_text(encoding="utf-8") for p in (APP / "screens").glob("*.js"))


def _rows():
    m = re.search(r"const MORE_FOCUS = \[(.*?)\n\s*\];", FOCUS, re.DOTALL)
    assert m, "список главных сценариев MORE_FOCUS не найден"
    return re.findall(r"\[\s*'[^']*',\s*'([^']+)',\s*'[^']+',\s*'([\w:]+)'\s*\]", m.group(1))


def test_exactly_five_scenarios_and_each_leads_somewhere():
    rows = _rows()
    assert len(rows) == 5, rows
    defined = set(re.findall(r"\bfunction\s+(\w+)\s*\(", ALL_JS))
    for title, fn in rows:
        if fn.startswith("goTab:"):
            assert fn[6:] in ("home", "bots", "accounts", "broadcasts", "more"), fn
        else:
            assert fn in defined, f"«{title}» ведёт в {fn}(), а такой функции нет"


def test_screen_module_is_loaded():
    assert '<script src="screens/more_focus.js"></script>' in HTML


def test_catalog_is_folded_but_not_lost():
    # Свёртка: каталог прячется классом focus, кроме времени поиска.
    assert re.search(r"#s-more\.focus:not\(\.lab-search\) :is\(#moreCatBar,\.sec,\.sec-desc,"
                     r"\.mgmt-grid,\.lab-toggle\)\{display:none!important\}", KIT)
    assert 'id="moreFocus"' in FOCUS and 'onclick="toggleAllSections()"' in FOCUS
    # Класс ставится при каждом открытии вкладки (buildMoreCategories).
    i = FOCUS.index("function buildMoreCategories()")
    assert "buildMoreFocus();" in FOCUS[i:i + 120]
    # Переход в раздел по ключу (плитка главной, меню, диплинк) раскрывает каталог.
    i = FOCUS.index("function openSection(key)")
    assert "setAllSections(true)" in FOCUS[i:i + 900]
    # Пять сценариев — не плитки каталога: у карт разделов и меню своих дублей нет.
    assert "class=\"mgmt-tile" not in FOCUS and "ui-scn" in FOCUS
