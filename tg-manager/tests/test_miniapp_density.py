"""Плотность интерфейса — общая для всех тем, но не ценой мест нажатия.

Владелец (14.12.2026): интерфейс «большой, неудобный, непрактичный», при этом
«мы мобильное приложение в первую очередь». Отсюда два свойства, которые
держит этот файл: слой плотности подключён для всех тем и стоит в каскаде
там, где побеждает, а ужатые кнопки, чипы и поля не стали меньше пальца
(кнопка и поле — от 34 px, чип и мини-кнопка — от 30 px), в том числе в теме
«Ева», которая ужимает сильнее.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
MINI = ROOT / "mini_app"
HTML = (MINI / "index.html").read_text(encoding="utf-8")
DENSITY = (MINI / "density.css").read_text(encoding="utf-8")
EVA = (MINI / "theme_eva.css").read_text(encoding="utf-8")


def test_density_layer_is_linked_for_every_theme_in_the_right_place():
    i_kit = HTML.index('href="ui_kit.css"')
    i_den = HTML.index('<link rel="stylesheet" href="density.css">')
    i_eva = HTML.index('href="theme_eva.css"')
    # После основных стилей и ui_kit (иначе проигрывает при равной
    # специфичности), но до «Евы» — у неё своя, более плотная раскладка.
    assert HTML.rindex("</style>", 0, i_kit) < i_kit < i_den < i_eva
    # Слой не привязан к теме: ни одного правила под data-theme / data-skin.
    assert "data-theme" not in DENSITY and "data-skin" not in DENSITY


def _rules(css: str):
    css = re.sub(r"/\*[\s\S]*?\*/", "", css)
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        yield [s.strip() for s in sel.split(",")], body


def _min_height(sel_tail: str, css: str):
    out = []
    for sels, body in _rules(css):
        if any(re.search(r"(^|\s)\." + re.escape(sel_tail) + r"$", s) for s in sels):
            m = re.search(r"min-height:(\d+(?:\.\d+)?)px", body)
            if m:
                out.append(float(m.group(1)))
    return out


def test_tap_targets_are_not_smaller_than_a_finger():
    floors = {"btn": 34, "inp": 34, "sel": 34, "chip": 30, "lf-chip": 30, "btn-mini": 30,
              "seg-opt": 30}
    seen = 0
    for css in (DENSITY, EVA):
        for cls, floor in floors.items():
            for v in _min_height(cls, css):
                seen += 1
                assert v >= floor, f".{cls} min-height {v}px < {floor}px"
    assert seen >= 8, "измеритель не нашёл правил — сломан он, а не вёрстка"


def test_header_buttons_stay_tappable():
    for css in (DENSITY, EVA):
        for sels, body in _rules(css):
            if any(s.endswith(".hdr-burger") for s in sels):
                assert re.search(r"height:3[6-9]px|height:4\dpx", body), body


def test_onboarding_step_button_wraps_under_text_on_phones():
    """Кнопка шага «Быстрого старта» сжимала текст до слова в строке."""
    i = HTML.index("const rows = (d.steps||[]).map(s =>")
    chunk = HTML[i:i + 2500]
    # Перенос — inline или классом-утилитой (ui_utils.css), вид тот же.
    assert ("flex-wrap:wrap" in chunk or "u-fw-wrap" in chunk) and "flex:1 1 200px" in chunk
