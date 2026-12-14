"""Закрытый текст меряется на ОСЕВШЕМ макете, и находка переживает повтор.

Обход экранов (14.12.2026) принёс находку «span.sec-btn под span.tab-ico
«Все →»» на главной. Проверено руками в том же окне (390×844) с осевшим
содержимым: `.sb` держит запас 74px, полоса навигации начинается на 786,
содержимое кончается на 770 — закрытого нет ничего. Находка была состоянием
МОМЕНТА: содержимое главной дорастает уже после прокрутки (ленивые блоки,
догрузка списков, запас снизу под плавающую кнопку), и замер, снятый сразу
после единственного прохода прокрутки, видит хвост, до которого просто ещё не
докрутили.

Правится измеритель, а не код: прокрутка повторяется, пока высота содержимого
растёт, и находка засчитывается, только если пережила второй замер. При этом
самопроверка мерки обязана остаться — «находок нет» и «мерить было нечем»
должны различаться.
"""
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "deploy" / "scripts" / "render_miniapp.mjs"
_TXT = _SRC.read_text(encoding="utf-8")


def test_the_sweep_scrolls_until_the_content_stops_growing():
    assert "async function scrollSettled(page)" in _TXT
    body = _TXT[_TXT.index("async function scrollSettled(page)"):]
    body = body[:body.index("\n}\n") + 3]
    assert "scrollHeight" in body, "повтор прокрутки не смотрит на рост содержимого"
    assert "for (let round" in body and "break" in body, (
        "прокрутка снова делает фиксированное число проходов без условия")


def test_a_covered_finding_must_survive_a_second_measurement():
    assert "async function measureCovered(page)" in _TXT
    body = _TXT[_TXT.index("async function measureCovered(page)"):]
    body = body[:body.index("\n}\n") + 3]
    assert body.count("COVERED.toString()") == 2, (
        "находка закрытого текста снова засчитывается с одного замера")
    assert "filter" in body and "includes" in body, (
        "второй замер не сверяется с первым — находка момента снова пройдёт")
    assert "stuck: true" in body, (
        "потеряно различие «находок нет» и «прокрутка не дошла»")


def test_both_walks_measure_the_same_way():
    """Проход по открывашкам и проход по вкладкам — одна мерка, не две копии."""
    assert _TXT.count("await measureCovered(page)") == 2, (
        "один из двух проходов снова мерит закрытый текст по-своему")
    # Прямой вызов COVERED остался только в самопроверке мерки и внутри
    # measureCovered/coveredWithSelection — в самих проходах его быть не должно.
    for walk in ("const { cv, se } = await measureCovered(page);",):
        assert walk in _TXT


def test_the_probes_do_not_count_a_folded_block_as_shown():
    """Содержимое свёрнутого `<details>` браузер не рисует, а прямоугольник есть.

    Восемь находок подряд вида «span.sec-btn под span.tab-ico «Все →»» были
    ровно этим: все «Все →» лежат внутри свёрнутых блоков главной
    (`details.home-fold`). Проверено 14.12.2026 в браузере: прямоугольник
    855..889, `closest('details').open === false`, `checkVisibility()` → false.
    """
    assert _TXT.count("_fold && !_fold.open") == 2, (
        "свёрнутый `details` снова числится показанным хотя бы одной меркой")


def test_the_control_element_of_the_self_check_lands_in_view():
    """Подопытная строка самопроверки обязана попадать ПОД полосу.

    `position:fixed` внутри экрана не привязан к окну: у `.screen` своё
    преобразование, и оно становится содержащим блоком — строка уезжала за
    край (замерено: прямоугольник −4484..−4460 при окне 844). Самопроверка
    при этом докладывала «найдено=true», потому что полоса накрывала ДРУГОЕ
    место, уже бывшее на экране: как только лишние находки ушли, мерка
    оказалась слепой. Координата считается в системе самого экрана.
    """
    body = _TXT[_TXT.index("async function coveredSelfCheck()"):]
    body = body[:body.index("\n}\n") + 3]
    assert "position:fixed;left:20px;bottom:200px" not in body, (
        "подопытная строка снова прибита к окну внутри преобразованного экрана")
    assert "scr.scrollTop + window.innerHeight" in body, (
        "координата подопытной строки считается не в системе экрана")


def test_the_self_check_is_still_there():
    """Мерка, которая не умеет покраснеть, ничего не доказывает."""
    assert "async function coveredSelfCheck()" in _TXT
    assert "заведомо закрытая строка" in _TXT
