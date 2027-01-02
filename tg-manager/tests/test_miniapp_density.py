"""Плотность интерфейса — общая для всех тем, но не ценой мест нажатия.

Владелец (14.12.2026): интерфейс «большой, неудобный, непрактичный», при этом
«мы мобильное приложение в первую очередь». Отсюда два свойства, которые
держит этот файл: слой плотности подключён для всех тем и стоит в каскаде
там, где побеждает, а ужатые кнопки, чипы и поля не стали меньше пальца
(кнопка и поле — от 34 px, чип — от 32 px, мини-кнопка — от 30 px), в том числе в теме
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
    # После основных стилей и ui_kit — иначе проигрывает при равной
    # специфичности. «Ева» подключается динамически и сильнее по специфичности.
    assert HTML.rindex("</style>", 0, i_kit) < i_kit < i_den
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
    floors = {"btn": 34, "inp": 34, "sel": 34, "chip": 32, "lf-chip": 32, "btn-mini": 30,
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
    assert "flex-wrap:wrap" in chunk and "flex:1 1 200px" in chunk


def test_bare_fields_get_the_app_field_look_without_beating_any_class():
    """Партия 2 компактных экранов (23.12.2026): <select>/<input> без класса
    («Лента ресурсов», «Кошелёк TON», поиск по аккаунтам) рисовался браузером —
    серый квадрат 18 px. Основа поля — с нулевой специфичностью (:where), чтобы
    любой класс, id или инлайн её перекрывал, и не ниже пальца."""
    m = re.search(r"\n:where\(\.screen[^{]*select[^{]*\{([^}]*)\}", DENSITY)
    assert m, "нет основы для голых полей в density.css"
    rule = m.group(1)
    assert re.search(r"min-height:(3[4-9]|4\d)px", rule), rule
    assert "background-color:var(--bg3)" in rule and "border-radius:var(--radius)" in rule


def test_empty_state_and_counters_are_compact():
    """Пустое состояние занимало до 230 px, плитка-счётчик со значком — 95 px:
    на «Сообщениях» первый экран телефона был одними заглушками."""
    body = {", ".join(sels): b for sels, b in _rules(DENSITY)}
    assert "padding:16px" in body[".empty"]
    assert "width:44px" in body[".empty-ico.has-svg"]
    grid = next(b for s, b in body.items() if s.startswith(".cards > .card:has(> .card-ico)"))
    assert "grid-template-columns:auto" in grid


def test_lists_keep_one_gutter_and_icon_buttons_stay_narrow():
    """Партия 3: на заполненных данных списки в обёртке с id стояли от края до края
    («Активность ресурсов», «Показать ещё»), в обёртке со своим отступом — вдвое
    от края («Пульс-отчёт», «Ход разогрева»), а кнопка-значок в конце строки
    растягивалась до 88 px и сжимала текст строки в столбик."""
    rules = [(", ".join(sels), b) for sels, b in _rules(DENSITY)]

    def body(fragment):
        return next(b for s, b in rules if fragment in s)

    assert "margin-left:16px" in body("div[id]:not([class]):not([style]) > .card")
    pager = body('div[id]:not([class]):not([style]) > .btn[style*="width:100%"]')
    assert "calc(100% - 32px)" in pager and "margin-left:16px" in pager
    assert "margin-left:0" in body('[style*="padding:0 16px"], [style*="margin:0 16px"]) > .lst')
    assert "margin-left:0" in body('[style*="display:grid"] > .card')
    icon = body(".li-right) > .btn")
    width = int(re.search(r"min-width:(\d+)px", icon).group(1))
    assert 34 <= width < 88
    assert "padding:0 16px" in body("#botList.bc-grid")


def test_open_dialog_is_not_covered_and_card_sections_stack():
    """Партия 4: полоса хода операции (z-index 400) лежала поверх открытого окна
    (200) и закрывала его поля и кнопку; заголовок раздела карточки бота или
    аккаунта ломался на две строки рядом с подсказкой."""
    rules = [(", ".join(sels), b) for sels, b in _rules(DENSITY)]
    assert any("#opLiveBar" in s and ".mbg.show" in s and "display:none" in b for s, b in rules)
    assert re.search(r"\.op-live\{[^}]*z-index:400", HTML), "проверка устарела: поменялся слой полосы"
    assert any("details.ui-resource-fold > summary" in s and "display:grid" in b for s, b in rules)
    assert any(s.strip() == ".modal > .lst" and "margin-left:0" in b for s, b in rules)
