"""Выбор каналов для публикации можно искать, а не прокручивать.

РАЗРЫВ. «Отметьте каналы» — это окошко в 260 точек, в которое сервер отдаёт
до пятисот строк. У владельца с сотнями каналов (а геосеть их и делает
сотнями) нужный канал ищется прокруткой, отметить сто — сто нажатий, а
подписи «показано N из M» не было вовсе: обрезанный список читался как весь.

Поиск идёт НА СЕРВЕРЕ (ручка каналов умеет `search`), иначе за потолком
страницы канала просто нет и найти его нельзя никаким отбором на экране.

Отметки живут в `MP_PICKED` по id, поэтому поиск и догрузка их не теряют —
это проверяется отдельно: иначе владелец, отметивший десять каналов и
набравший запрос, молча терял бы выбор.
"""
from __future__ import annotations

import re

from tests.miniapp_source import js_function, miniapp_everything


def test_the_picker_asks_the_server_not_the_loaded_page():
    body = js_function("loadMpChannelPicker")
    assert "search=" in body, (
        "поиск по загруженной странице не найдёт канал, который в неё не "
        "попал — отбор обязан уходить на сервер")
    assert "MP_CHAN_Q" in body, "экран не передаёт сам запрос"
    assert "MP_CHAN_PAGE" in body and "offset=" in body, (
        "потолок страницы и смещение прибиты в адресе")


def test_the_search_is_debounced():
    body = js_function("mpChanSearch")
    assert "setTimeout" in body, (
        "запрос уходит на каждую букву — на сотнях каналов это очередь "
        "запросов вместо поиска")
    assert "MP_CHAN_OFFSET = 0" in body, (
        "после нового запроса страница обязана начинаться с начала")


def test_the_picker_says_how_many_there_are():
    body = js_function("loadMpChannelPicker")
    assert "totalOf(" in body, "итог берётся из длины куска, а не из ответа"
    assert "moreBtn(" in body, (
        "у обрезанного списка нет двери к остальному: усечение читается как "
        "«каналов больше нет»")
    assert "mpChanNote" in body, "подписи «показано N из M» нет"


def test_an_empty_search_is_not_an_empty_account():
    body = js_function("loadMpChannelPicker")
    i = body.index("if (!chs.length")
    branch = body[i:i + 400]
    assert "MP_CHAN_Q" in branch, (
        "пустой результат поиска неотличим от «каналов нет»: совет к ним "
        "разный — сбросить запрос или создать канал")


def test_bulk_marking_keeps_earlier_choices():
    all_fn = js_function("mpChanPickAll")
    none_fn = js_function("mpChanPickNone")
    assert "MP_CHAN_SHOWN" in all_fn and "MP_CHAN_SHOWN" in none_fn, (
        "отбор «все/снять» работает не по показанным строкам")
    assert "MP_PICKED.has(id)" in all_fn, (
        "«отметить все» переключает уже отмеченные — часть выбора снимется")
    assert "toggleMpChannel" in all_fn and "toggleMpChannel" in none_fn, (
        "отметка ставится мимо общей двери: значок и счётчик разойдутся "
        "с набором")


def test_marks_survive_a_search():
    body = js_function("loadMpChannelPicker")
    tail = body[body.index("pageHtml = chs.map"):]
    assert "MP_PICKED.has(id)" in tail, (
        "после поиска отмеченные строки перерисовываются неотмеченными: "
        "владелец видит, что выбор пропал, хотя он в наборе")


def test_the_handlers_exist():
    """Кнопка, ведущая в несуществующую функцию, — тупик с видимым нажатием."""
    src = miniapp_everything()
    for fn in ("mpChanSearch", "mpChanMore", "mpChanPickAll", "mpChanPickNone"):
        assert re.search(r"function\s+" + fn + r"\s*\(", src), f"нет функции {fn}"
        assert f"{fn}()" in src, f"{fn} никто не зовёт — кнопки нет"
