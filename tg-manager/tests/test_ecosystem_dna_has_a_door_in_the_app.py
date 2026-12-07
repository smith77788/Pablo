"""У ДНК экосистемы есть дверь на экране, а не только ручка на сервере.

Ручка без кнопки — это умение, которого для владельца нет: ровно так семь
готовых разделов этого продукта были недоступны (см. CLAUDE.md про каталог
«Все функции»). Поэтому проводка проверяется отдельно от ручек.

Отдельно проверяется, что ввод имени идёт через общую модалку `askPrompt`:
нативного `prompt()` внутри Telegram WebView может не быть вовсе, и кнопка
тогда молча ничего не делает.
"""
from __future__ import annotations

import re

from tests.miniapp_source import js_function, miniapp_everything


def test_the_card_offers_all_three_abilities():
    body = js_function("openEcoDetail")
    for call, what in (("ecoDnaCapture()", "снять слепок"),
                       ("ecoDnaPick()", "применить слепок"),
                       ("ecoClone()", "клонировать экосистему")):
        assert call in body, f"в карточке экосистемы нет кнопки «{what}»"
    assert "ecoDnaBox" in body, "списку слепков некуда вставиться"


def test_every_button_leads_to_a_function_that_exists():
    src = miniapp_everything()
    for fn in ("ecoDnaCapture", "ecoDnaPick", "ecoDnaApply", "ecoDnaDelete",
               "ecoDnaMore", "ecoClone"):
        assert re.search(r"function\s+" + fn + r"\s*\(", src), f"нет функции {fn}"


def test_the_routes_are_the_ones_the_server_registered():
    from tests.miniapp_source import api_routes

    routes = api_routes()
    for path in ("/api/miniapp/ecosystem_dna",
                 "/api/miniapp/ecosystem_dna/{dna_id}",
                 "/api/miniapp/ecosystem/{eco_id}/dna/capture",
                 "/api/miniapp/ecosystem/{eco_id}/dna/apply",
                 "/api/miniapp/ecosystem/{eco_id}/clone"):
        assert path in routes, f"маршрут {path} не зарегистрирован"


def test_text_input_uses_the_shared_modal():
    for fn in ("ecoDnaCapture", "ecoClone"):
        body = js_function(fn)
        assert "askPrompt(" in body, (
            f"{fn} спрашивает имя нативным prompt — внутри Telegram WebView "
            "его может не быть, и кнопка просто не работает")
        assert not re.search(r"(?<![A-Za-z])prompt\(", body.replace("askPrompt(", "")), (
            f"{fn}: остался нативный prompt")


def test_applying_a_dna_asks_first_and_says_what_changed():
    body = js_function("ecoDnaApply")
    assert "askConfirm(" in body, (
        "слепок меняет настройки экосистемы без вопроса")
    assert "d.message" in body, (
        "экран сам сочиняет итог вместо того, что назвал сервер — а имена "
        "полей по-русски знает сервер")


def test_the_dna_list_is_not_a_silent_slice():
    body = js_function("ecoDnaPick")
    assert "totalOf(" in body and "moreBtn(" in body, (
        "список слепков обрезается молча")
    assert "errHtml(" in body, (
        "сбой загрузки стирает блок, и это читается как «слепков нет»")
