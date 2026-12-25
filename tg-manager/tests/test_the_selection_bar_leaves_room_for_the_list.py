"""Полоса действий над выделением закрывала последние строки списка навсегда.

`.sel-bar` прибита к низу окна (`position:fixed`) и лежит ПОВЕРХ списка — места
в потоке она не занимает. Запас снизу у прокручиваемого ящика был рассчитан
ровно на нижнюю навигацию: `padding-bottom: var(--tab-h) + var(--safe-b) + 16px`.
Полоса выше неё и примерно вдвое толще, и всё, что под неё попадало, достать
было нечем: прокрутка уже в упоре.

Нашёл обход экранов (`deploy/scripts/render_miniapp.mjs`), когда научился
нажимать ту же ссылку «Все», что и владелец, и мерить закрытое в упоре
прокрутки: на вкладке «Аккаунты» закрыто 4 элемента, на вкладке «Боты» — 6.
Без режима выбора те же вкладки чистые — потому беду и не видели.

Полос выделения в приложении три (аккаунты, боты, каналы), и каждая
переключается в своём месте. Проверка требует, чтобы место списку выделяли все
три: пропущенная вернёт ровно прежнюю беду на одном экране, а отчёт обхода на
остальных будет зелёным.
"""
from __future__ import annotations

import re

from tests.miniapp_source import miniapp_source

_WRAPS = ("accSelBar", "chSelBar", "botSelBar", "ppSelBar")


def _block(src: str, head: str) -> str:
    """Тело функции по скобкам, а не по длине.

    Первая редакция брала его регуляркой с потолком в 1400 знаков: функция
    подросла на один комментарий, и проверки начали падать на здоровом коде —
    то есть мерить длину комментария вместо того, что в функции написано.
    """
    i = src.index(head)
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
    raise AssertionError(f"не закрыта скобка у {head!r}")


def _helper() -> str:
    src = miniapp_source()
    assert "function syncSelBarGap(" in src, (
        "помощник, выделяющий полосе место, пропал")
    return _block(src, "function syncSelBarGap(")


def _all_sources() -> str:
    return miniapp_source()


def test_the_room_goes_to_the_box_that_actually_scrolls():
    """Первая правка давала запас `.sb` — и на экране каналов не помогла.

    Там прокручивается не `.sb`, запас уходил туда, где его никто не крутит, и
    обход нашёл восемь закрытых элементов ровно на экране, про который уже было
    написано «исправлено». Ящик ищется по факту: `scrollHeight > clientHeight`.
    """
    fn = _helper()
    assert "scrollHeight - el.clientHeight" in fn, (
        "ящик для запаса снова выбирается по классу, а не по факту прокрутки")


def test_the_gap_is_measured_not_guessed():
    """Высота полосы зависит от числа кнопок и от ширины экрана."""
    fn = _helper()
    assert "getBoundingClientRect" in fn, (
        "высота полосы снова взята числом, а не померена: на 320 кнопки лягут "
        "в другое число рядов, и запас разойдётся с полосой")
    assert "paddingBottom" in fn and "getComputedStyle" in fn, (
        "запас больше не складывается с собственным отступом ящика")


def test_the_gap_does_not_pile_up_on_itself():
    """Базовый отступ читается, только когда свой запас уже снят."""
    fn = _helper()
    # Ящиков теперь ДВА (прокручиваемый и `.sb`-держатель кнопки «Загрузить
    # ещё»), и снятие идёт циклом по ним — измеритель держал прежнюю форму с
    # одной переменной `box` и краснел на здоровом коде (14.12.2026).
    i_clear = fn.find("b.style.paddingBottom = ''")
    i_read = fn.find("getComputedStyle(b)")
    assert 0 <= i_clear < i_read, (
        "базовый отступ читается вместе со своим запасом — он сложится сам с "
        "собой на каждом переключении режима выбора")


def test_every_selection_bar_asks_for_its_room():
    """Пропущенная полоса вернёт прежнюю беду ровно на одном экране."""
    src = _all_sources()
    missing = [w for w in _WRAPS if f"syncSelBarGap('{w}')" not in src]
    assert not missing, (
        f"полосы выделения без выделенного места: {missing} — на этих экранах "
        "хвост списка снова не достать")


def test_the_room_is_taken_back_when_the_bar_closes():
    """Иначе внизу списка навсегда останется пустая полоса в сотню пикселей."""
    fn = _helper()
    assert re.search(r"for \(const b of boxes\) b\.style\.paddingBottom = '';"
                     r"\s*\n\s*if \(!open\) return;", fn), (
        "закрытая полоса больше не возвращает списку место")


def test_the_toggle_and_the_gap_are_not_separated():
    """Место выделяется там же, где полоса показывается, — иначе разойдутся."""
    src = _all_sources()
    for wrap in _WRAPS:
        # Показ полосы пишут по-разному: где-то
        # `getElementById('x').style.display`, где-то сначала `const bar =
        # getElementById('x')`, а потом `bar.style.display`. Проверять форму
        # записи значит краснеть на здоровом коде, поэтому ищем ЛЮБОЕ
        # упоминание полосы, рядом с которым стоит запас.
        spots = [i for i in range(len(src))
                 if src.startswith(f"'{wrap}'", i)]
        assert spots, f"полоса {wrap} не упоминается нигде"
        assert any(f"syncSelBarGap('{wrap}')" in src[i:i + 700] for i in spots), (
            f"у {wrap} показ полосы и запас под неё разъехались по разным "
            "местам: следующая правка тронет одно и не тронет другое")


def test_the_probe_still_bites_a_separated_toggle():
    """Соседство мерится окном, а не строкой: между показом и запасом законно

    стоит перерисовка списка (`renderBots()`), и требовать соседних строк
    значило мерить форматирование. Но окно обязано быть конечным — иначе
    проверка перестанет видеть расхождение вовсе.
    """
    far = ("getElementById('botSelBar').style.display = 'none';\n"
           + "  noop();\n" * 300)
    show = far.index("'botSelBar'")
    assert "syncSelBarGap('botSelBar')" not in far[show:show + 700], (
        "окно соседства стало бесконечным — расхождение больше не видно")

def test_the_room_counts_the_overlap_and_not_the_bar_height():
    """Запас — не высота полосы: она прибита на `bottom:60px`.

    Между полосой и низом ящика есть ещё зазор, и его тоже надо отыграть,
    иначе при докрученной до упора прокрутке последняя строка встаёт ровно
    под полосу. Обход в режиме сбоя нашёл это 25.12.2026 на пуле прокси:
    запас 136 (высота полосы плюс 12) при необходимых 238 — под полосой
    лежали пустое состояние «Добавьте SOCKS5/HTTP прокси» и его кнопка
    «➕ Добавить», то есть добавить первый прокси из режима выбора было нечем.

    Числом это не задать: высота полосы зависит от числа кнопок и ширины
    экрана, а нижний зазор у вкладки и у вложенного экрана разный (таббар).
    """
    fn = _helper()
    assert "bar.getBoundingClientRect().top" in fn, (
        "запас снова считается от высоты полосы, а не от перекрытия")
    assert "window.innerHeight" in fn, (
        "ящик выше окна отдаст запас за краем экрана — там его никто не "
        "увидит")
    assert "Math.max(0" in fn, (
        "полоса выше ящика даст отрицательный запас")


def test_the_room_goes_to_the_box_that_is_actually_scrolled():
    """На вложенном экране прокручивается сам `.screen`, а `.sub-sb` внутри
    него — с `overflow:visible`: запас, выданный ему, не делает ничего.
    Замер 25.12.2026 это и показал — после такой «правки» запас на пуле
    прокси стал 0."""
    fn = _helper()
    assert "scr.querySelector('.sb') || scr" in fn, (
        "держатель снова ищется среди непрокручиваемых ящиков")
    i_scrolled = fn.index("scrollHeight - el.clientHeight")
    i_boxes = fn.index("const boxes = [scrolled, holder]")
    assert i_scrolled < i_boxes
