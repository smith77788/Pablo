"""Классы-утилиты, шкала шрифта и пять главных сценариев мини-аппа.

Аудит 14.12.2026 (пункт 5): мини-апп — один HTML с тысячами inline-стилей и
шрифтами от 9 до 22 px вперемешку. Пересборка держится на трёх вещах, и
каждую стережёт тест ниже:

* повторяющиеся объявления живут в классах `u-…` (mini_app/ui_utils.css,
  собирается deploy/scripts/miniapp_inline_styles.py) — число inline-стилей
  не растёт обратно;
* размер шрифта до 24 px задаётся только токеном шкалы `--ui-fs-*`;
* экран «Разделы» открывается пятью сценариями, каталог — за «Все разделы».
"""
from __future__ import annotations

import importlib.util
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "mini_app"
HTML = (APP / "index.html").read_text(encoding="utf-8")
SCREENS = {p.name: p.read_text(encoding="utf-8") for p in sorted((APP / "screens").glob("*.js"))}
MODULES = {p.name: p.read_text(encoding="utf-8") for p in sorted(APP.glob("*.js"))
           if p.name not in ("telegram-web-app.js", "sw.js")}
CSS = {p.name: p.read_text(encoding="utf-8") for p in sorted(APP.glob("*.css"))}

#: Было 5 806 (index.html 4 022 + screens 1 784) до переноса в утилиты.
#: Потолок — нынешнее число: новый экран собирается на компонентах ui_kit.js
#: и классах, а не на style="…" (docs/DESIGN_SYSTEM.md).
INLINE_STYLE_CEILING = 3981


def _codemod():
    spec = importlib.util.spec_from_file_location(
        "miniapp_inline_styles", ROOT / "deploy" / "scripts" / "miniapp_inline_styles.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_inline_styles_do_not_grow_back():
    n = HTML.count('style="') + sum(t.count('style="') for t in SCREENS.values())
    assert n <= INLINE_STYLE_CEILING, (
        f'inline-стилей {n} при потолке {INLINE_STYLE_CEILING}: повторяющееся объявление — '
        f"класс u-… (python deploy/scripts/miniapp_inline_styles.py --apply) или компонент ui_kit")


def test_utility_stylesheet_is_linked_and_in_sync():
    assert '<link rel="stylesheet" href="ui_utils.css">' in HTML
    cm = _codemod()
    pairs = cm.known_pairs()
    assert len(pairs) >= 50, "из ui_utils.css не прочиталось ни одной утилиты — сломан разбор"
    assert CSS["ui_utils.css"] == cm.build_css(pairs), (
        "ui_utils.css разошёлся с разметкой: перезапустите "
        "python deploy/scripts/miniapp_inline_styles.py --apply")


def test_every_used_utility_class_is_defined():
    defined = set(re.findall(r"\.(u-[\w-]+)", CSS["ui_utils.css"]))
    used: set[str] = set()
    for text in [HTML, *SCREENS.values()]:
        for val in re.findall(r'class="([^"]*)"', text):
            used.update(c for c in val.split() if re.fullmatch(r"u-[\w-]+", c))
    assert used, "в разметке не нашлось ни одного класса u-… — сломан разбор"
    assert not (used - defined), f"классы без правила в ui_utils.css: {sorted(used - defined)}"


def test_utility_rule_keeps_inline_strength():
    """Правило утилиты обязано перебивать любые правила таблиц (как inline),
    иначе перенос меняет вид: `.btn{width:auto}` победил бы `.u-w-100p`."""
    rules = re.findall(r"^(:is\(\.u-[\w-]+,#_u#_u#_u\))\{[a-z-]+:[^}]+\}$", CSS["ui_utils.css"], re.MULTILINE)
    body = [ln for ln in CSS["ui_utils.css"].splitlines() if ln.startswith(":is(")]
    assert rules and len(rules) == len(body), "правило утилиты без усиления :is(…,#_u#_u#_u)"


def test_utility_classes_are_not_js_hooks():
    """Слова u-… не попадают в словарь отложенной разметки
    (services/miniapp_lazy._words): поиск элемента по такому классу не
    наполнил бы отложенные экраны. Поэтому утилиты — только вид."""
    bad = []
    for name, text in {"index.html": HTML, **SCREENS, **MODULES}.items():
        for m in re.finditer(r"""(?:querySelector(?:All)?|closest|matches|getElementsByClassName)\(\s*['"`][^'"`]*\bu-[a-z]""", text):
            bad.append(f"{name}: {m.group(0)}")
    assert not bad, bad
    from services import miniapp_lazy as lz
    words, _ids = lz._words('<div class="row u-c-hint u-text-sm">x</div>')
    assert "row" in words and not any(w.startswith("u-") for w in words)


def test_font_sizes_come_from_the_scale():
    """До 24 px размер шрифта — только токен --ui-fs-*: пять ступеней вместо
    двадцати значений вперемешку. Крупные числа и значки (24+) — свои."""
    small = []
    for name, text in {"index.html": HTML, **SCREENS, **MODULES, **CSS}.items():
        for m in re.finditer(r"font-size\s*:\s*(\d+(?:\.\d+)?)px", text):
            if float(m.group(1)) < 24:
                small.append(f"{name}:{text[:m.start()].count(chr(10)) + 1} {m.group(0)}")
    assert not small, "размер шрифта мимо шкалы (--ui-fs-xs/sm/—/lg/xl): " + ", ".join(small[:20])
    scale = dict(re.findall(r"(--ui-fs[\w-]*)\s*:\s*(\d+)px", CSS["ui_kit.css"]))
    assert scale == {"--ui-fs-xs": "11", "--ui-fs-sm": "13", "--ui-fs": "15",
                     "--ui-fs-lg": "17", "--ui-fs-xl": "22"}, scale


def test_sections_screen_opens_with_five_scenarios():
    m = re.search(r"const MORE_FOCUS = \[(.*?)\n\s*\];", HTML, re.DOTALL)
    assert m, "список главных сценариев MORE_FOCUS не найден"
    rows = re.findall(r"\[\s*'[^']*',\s*'([^']+)',\s*'[^']+',\s*'([\w:]+)'\s*\]", m.group(1))
    assert len(rows) == 5, rows
    defined = set(re.findall(r"\bfunction\s+(\w+)\s*\(", HTML + "".join(SCREENS.values())))
    for title, fn in rows:
        if fn.startswith("goTab:"):
            assert fn[6:] in ("home", "bots", "accounts", "broadcasts", "more"), fn
        else:
            assert fn in defined, f"«{title}» ведёт в {fn}(), а такой функции нет"
    # Каталог свёрнут по умолчанию, но не потерян: свёртку снимают поиск и
    # переход в раздел по ключу.
    assert '<div class="screen focus" id="s-more">' in HTML
    assert re.search(r"#s-more\.focus:not\(\.lab-search\) :is\(#moreCatBar,\.sec,\.sec-desc,\.mgmt-grid,\.lab-toggle\)", HTML)
    i = HTML.index("function openSection(key)")
    assert "setAllSections(true)" in HTML[i:i + 900], "переход в раздел по ключу не раскрывает каталог"
