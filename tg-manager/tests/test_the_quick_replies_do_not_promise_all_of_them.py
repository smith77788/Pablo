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


def test_the_ecosystem_picker_admits_its_ceiling():
    """Та же молчаливая обрезка — в выпадашке экосистем фабрики ботов.

    Запрос берёт первые 300 (`?limit=300`), ручка отдаёт `page.total`, а
    список показывал ровно то, что пришло. Владелец листает, не находит
    экосистему и решает, что она удалена: привязка делается один раз при
    создании бота, и ошибиться здесь дороже, чем в поиске.
    """
    src = js_function("_bfLoadEcosystems")
    assert "page.total" in src, "обрезка не замечается — ручка про неё говорит"
    assert "Показаны первые" in src, "список молча обрезан"
    assert "disabled" in src, (
        "строка-пояснение выбирается как экосистема — привяжут пустоту")
    assert "_ecoTotal>options.length" in src.replace(" ", ""), (
        "пояснение показывается и там, где всё поместилось")


def test_a_long_choice_list_can_be_searched():
    """Сказать «первые 100 из 240» — половина дела: найти нужное всё равно

    нечем. В окно выбора помещается пять-шесть строк, и сотню шаблонов,
    аккаунтов или каналов владелец листает пальцем до конца. Поле поиска
    добавлено в ОБЩЕЕ окно выбора (`askChoice`), поэтому его получают все
    двадцать пять экранов, которые им пользуются, а не один.

    Отбор идёт по уже пришедшим строкам: запроса к серверу отсюда нет, и
    обещать «найдено всё» нельзя — подпись честно называет, среди скольких
    идёт поиск.
    """
    src = js_function("askChoice")
    assert "ASK_CHOICE_FIND_FROM" in src, (
        "поиск появляется всегда — на списке из пяти строк это лишняя строка")
    assert "Поиск среди ' + options.length" in src, (
        "поле не говорит, среди скольких строк ищет")
    assert "o.sub" in src.split("const hay")[1].split("\n")[0], (
        "поиск не смотрит в подпись строки — по тексту шаблона не найти")
    assert "Ничего не подошло" in src, (
        "пустая выдача выглядит как сломанный список")
    # Фокус не ставится сам: на телефоне клавиатура закроет список.
    assert ".focus()" not in src.split("const find")[1].split("}")[0]


def test_the_node_owner_picker_admits_its_ceiling():
    """Третья молчаливая обрезка того же вида — выпадашка участников в графе
    сообщества. Берёт первых 200, а `list_members` отдаёт `total`.

    Владельца узла назначают ОДИН раз при создании: не найдя человека в
    списке, его заводят без владельца — и некому вести проект.
    """
    src = js_function("cbGraphAddForm")
    assert "r.total" in src, "общее число не читается"
    assert "Показаны первые" in src, "список молча обрезан"
    assert "disabled" in src, "пояснение можно выбрать как участника"
