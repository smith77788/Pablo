"""«Все шаблоны · 100», когда их 240.

РАЗРЫВ. Строка быстрых ответов во «Входящих» и в чате архива просит у ручки
`/api/miniapp/templates?limit=100` и подписывает кнопку длиной ПРИШЕДШЕГО
списка: «📝 Все шаблоны · 100». Ручка при этом отдаёт `total` по всему набору
и страницу обрезает сама. У владельца с 240 шаблонами кнопка обещала все,
открывала первую сотню, а искомого шаблона в ней не было — и человек заводил
его заново, пополняя тот же список, который не помещается.

ЧТО СТАЛО. Подпись говорит «100 из 240», а заголовок выбора — «первые 100 из
240». Пока всё поместилось, подпись остаётся ровным числом: лишнее «из»
читается как обрезка там, где её нет.

ПОЧЕМУ НЕ ПОДНЯЛИ ПОТОЛОК. Список в `askChoice` прокручивается руками, и на
240 строках он бесполезен; честная подпись — это обещание не врать, а не
замена поиску. Поиск у ручки есть (`?q=`), и сузить набор можно им.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import js_function, source_of  # noqa: E402


def test_the_total_comes_from_the_route_and_not_from_the_page():
    """`total` ручки — единственный источник «скольких всего»."""
    for fn in ("vaultQuickReplies", "_ibQuickReplies"):
        src = js_function(fn)
        assert "r.total" in src, (
            f"{fn} не читает total — подпись снова станет длиной страницы")


def test_the_label_says_how_many_of_how_many():
    label = js_function("tplCapLabel")
    assert "' из '" in label, "подпись не говорит, из скольких"
    assert "n > shown" in label, (
        "подпись добавляет «из N» всегда — на полном списке это читается как "
        "обрезка")
    for fn, chip in (("vaultQuickReplies", "Все · "),
                     ("_ibQuickReplies", "Все шаблоны · ")):
        src = js_function(fn)
        assert "tplCapLabel(" in src, f"{fn} подписывает кнопку сам"
        assert chip in src


def test_the_picker_title_admits_the_slice():
    src = js_function("tplPickFrom")
    assert "первые " in src, "заголовок выбора не признаётся, что список обрезан"
    # Обрезка объявляется только тогда, когда она есть.
    assert "n > rows.length" in src


def test_both_screens_hand_the_total_to_the_shared_picker():
    """Общая дверь выбора одна: забыть передать total значит снова обещать
    весь набор на обрезанном списке."""
    for fn, var in (("vaultPickTpl", "_vqTotal"), ("inboxPickTpl", "_ibTplTotal")):
        src = js_function(fn)
        assert f"tplPickFrom(" in src and var in src, (
            f"{fn} зовёт выбор без общего числа")


def test_the_total_falls_back_to_the_page_and_never_to_nan():
    """Ручка старой версии могла не прислать total: подпись обязана остаться
    числом, а не «100 из NaN»."""
    for fn in ("vaultQuickReplies", "_ibQuickReplies"):
        src = js_function(fn)
        assert "Number.isFinite" in src, (
            f"{fn} верит total на слово — без него подпись напечатает NaN")
        assert "templates.length" in src
