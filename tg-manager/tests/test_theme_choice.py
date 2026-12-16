"""Тема выбирается вручную: авто, светлая, тёмная.

Мини-апп брал тему у Telegram и только у него. Тема в Telegram одна на всё
приложение, а мини-апп открыт часами: работать ночью в светлой теме (или
наоборот днём в тёмной) человек не обязан, и переключить это было нельзя.

Проверяется на настоящем бутстрапе темы (node): что свой выбор сильнее
клиента, что «авто» возвращает слушание клиента и что сломанное хранилище
не ломает запуск — тема применяется ДО первой отрисовки, и исключение здесь
означало бы белый экран.
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest
from tests.miniapp_source import miniapp_source

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = miniapp_source()

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="нужен node")


def _fn(name: str) -> str:
    m = re.search(r"\n  function " + name + r"\([\s\S]*?\n  }\n", HTML)
    assert m, name
    return m.group(0).replace("\n  ", "\n")


def _run(src: str):
    return json.loads(subprocess.check_output(["node", "-e", src], text=True))


_STAND = """
var THEME_KEY = 'infragram_theme';
var _LS = {};
var localStorage = { getItem: k => _LS[k] == null ? null : _LS[k],
                     setItem: (k, v) => { _LS[k] = String(v); },
                     removeItem: k => { delete _LS[k]; } };
var tg = { colorScheme: 'light' };
var mq = { matches: true };
function inTelegram() { return true; }
"""


def test_my_choice_beats_the_client_theme():
    out = _run(_STAND + _fn("savedScheme") + _fn("savedSkin") + _fn("scheme") + r"""
const auto = scheme();                 // клиент светлый — берём светлую
_LS[THEME_KEY] = 'dark';
const mine = scheme();
_LS[THEME_KEY] = 'мусор';              // чужое значение — не тема
const junk = scheme();
delete _LS[THEME_KEY];
console.log(JSON.stringify({auto, mine, junk, back: scheme()}));
""")
    assert out == {"auto": "light", "mine": "dark", "junk": "light", "back": "light"}


def test_a_broken_storage_does_not_break_the_launch():
    """Тема применяется до первой отрисовки: исключение здесь — белый экран."""
    out = _run("""
var THEME_KEY = 'infragram_theme';
var localStorage = { getItem() { throw new Error('заблокировано'); } };
var tg = { colorScheme: 'dark' };
var mq = { matches: false };
function inTelegram() { return true; }
""" + _fn("savedScheme") + _fn("savedSkin") + _fn("scheme") + r"""
console.log(JSON.stringify({scheme: scheme()}));
""")
    assert out == {"scheme": "dark"}


def test_the_switch_is_on_the_settings_screen():
    assert 'id="set-theme"' in HTML, "переключателя темы нет в настройках"
    assert "function renderThemeRow()" in HTML and "function setAppTheme(" in HTML
    assert "renderThemeRow();" in HTML.split("async function openSettings()")[1][:1200], (
        "настройки открываются, не показав выбранную тему")
    assert "window.__setTheme" in HTML and "window.__themeMode" in HTML
    # Подписи — по-русски, значения — те, что понимает бутстрап.
    for v in ("'auto'", "'light'", "'dark'"):
        assert v in HTML
    assert "Авто" in HTML and "Светлая" in HTML and "Тёмная" in HTML


# ── Тема «EVA» (пульт NERV, по мотивам EVA-UI) ─────────────────────────────

CSS_EVA = (ROOT / "mini_app" / "theme_eva.css").read_text(encoding="utf-8")


def test_eva_is_a_dark_skin_on_top_of_the_owner_choice():
    """EVA всегда тёмная и сильнее клиента; мусор в хранилище — не EVA."""
    out = _run(_STAND + _fn("savedScheme") + _fn("savedSkin") + _fn("scheme") + r"""
_LS[THEME_KEY] = 'eva';
const eva = {scheme: scheme(), skin: savedSkin()};
_LS[THEME_KEY] = 'EVA';
const junk = {scheme: scheme(), skin: savedSkin()};
_LS[THEME_KEY] = 'dark';
const dark = {scheme: scheme(), skin: savedSkin()};
console.log(JSON.stringify({eva, junk, dark}));
""")
    assert out == {"eva": {"scheme": "dark", "skin": "eva"},
                   "junk": {"scheme": "light", "skin": ""},
                   "dark": {"scheme": "dark", "skin": ""}}


def test_eva_survives_a_broken_storage():
    out = _run("""
var THEME_KEY = 'infragram_theme';
var localStorage = { getItem() { throw new Error('заблокировано'); } };
""" + _fn("savedSkin") + r"""
console.log(JSON.stringify({skin: savedSkin()}));
""")
    assert out == {"skin": ""}


def test_eva_is_offered_in_settings_and_wired_end_to_end():
    assert "{ value: 'eva', label: '⚠️ Ева' }" in HTML
    assert "mode === 'eva'" in HTML.split("window.__setTheme = function")[1][:400]
    assert "savedSkin() || savedScheme()" in HTML
    # Атрибут ставится и снимается — иначе выключенная EVA оставалась бы до перезапуска.
    assert "root.setAttribute('data-skin', skin)" in HTML and "root.removeAttribute('data-skin')" in HTML
    # Стили «Евы» подключаются только при выбранной «Еве», а не всем подряд:
    # иначе каждый платит за них в первом открытии.
    assert '<link rel="stylesheet" href="theme_eva.css">' not in HTML
    boot = HTML.split("function apply()")[1][:2500]
    assert "skin === 'eva'" in boot and "l.href = 'theme_eva.css'" in boot


def test_eva_css_only_acts_under_the_skin_attribute():
    """Без выбора EVA приложение выглядит как раньше: каждое правило под data-skin."""
    body = re.sub(r"/\*[\s\S]*?\*/", "", CSS_EVA)
    body = re.sub(r"@font-face\{[^}]*\}", "", body)
    body = re.sub(r"@media[^{]*\{", "", body)
    sels = [s.strip() for s in re.findall(r"([^{}]+)\{", body)]
    assert sels, "в theme_eva.css не найдено правил"
    for sel in sels:
        for part in sel.split(","):
            assert 'data-skin="eva"' in part, f"правило вне темы EVA: {part!r}"


def test_eva_fonts_are_ours_and_exist():
    """CSP пускает шрифты только со своего адреса — файлы обязаны лежать рядом."""
    urls = re.findall(r"url\(([^)]+)\)", CSS_EVA)
    assert urls
    for u in urls:
        assert not u.startswith(("http", "//")), u
        assert (ROOT / "mini_app" / u).is_file(), u
    # Кириллица обязана быть у основного шрифта — интерфейс по-русски.
    assert "roboto-condensed-cyrillic" in CSS_EVA and "oswald-cyrillic" in CSS_EVA


def _lum(h):
    c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _contrast(a, b):
    x, y = _lum(a), _lum(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


def test_eva_palette_is_readable():
    v = dict(re.findall(r"--([a-z0-9-]+):(#[0-9a-f]{6})", CSS_EVA))
    for name, need in (("text", 7), ("hint", 4.5), ("accent", 4.5), ("red", 4.5),
                       ("green", 4.5), ("blue", 4.5)):
        for bg in ("bg", "bg2", "bg3"):
            assert _contrast(v[name], v[bg]) >= need, (name, bg, _contrast(v[name], v[bg]))
    assert _contrast(v["btn-text"], v["btn-solid"]) >= 4.5


def test_eva_rules_win_without_relying_on_cascade_order():
    """Файл подключается динамически, его место в каскаде не гарантировано:
    каждое правило обязано быть сильнее базового по специфичности."""
    body = re.sub(r"/\*[\s\S]*?\*/", "", CSS_EVA)
    body = re.sub(r"@font-face\{[^}]*\}", "", body)
    body = re.sub(r"@media[^{]*\{", "", body)
    for sel in re.findall(r"([^{}]+)\{", body):
        for part in sel.split(","):
            part = part.strip()
            if part.startswith("html[") or part.startswith(":root["):
                continue
            raise AssertionError(f"правило не начинается с html[data-skin]: {part!r}")
