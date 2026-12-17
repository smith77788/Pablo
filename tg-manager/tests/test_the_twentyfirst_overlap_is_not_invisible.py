"""Пересечения аудиторий обрывались на двадцатом и назывались «сильными».

РАЗРЫВ. Экран «Граф» показывал две вещи рядом: плитку «Сильных пересечений: N»
(честный COUNT по всей таблице) и список под ней — `/api/miniapp/graph/overlaps`
с `LIMIT 20` в запросе и голым массивом в ответе. У владельца с тремя десятками
каналов плитка писала, скажем, 46, а в списке было двадцать строк и ни кнопки,
ни подписи: двадцать первая пара — та самая, из-за которой аудитории дублируются
и реклама идёт дважды по одним людям, — была недостижима НИЧЕМ. Голый массив
усугублял: в такой ответ итог положить некуда, поэтому обрыв нельзя было даже
назвать.

ЧТО СТАЛО. Ручка берёт `limit`/`offset` (по умолчанию те же 20), отдаёт
`items`/`total`/`page`, а экран дособирает страницы кнопкой «Показать ещё ·
N из M». Порядок дополнен до однозначного (`overlap_pct DESC, shared_users DESC,
na.id, nb.id`): при равных процентах страницы на одном лишь `overlap_pct`
перемешиваются между запросами, и кнопка «ещё» показывала бы те же пары.

ЛОВУШКА ЭТОГО МЕСТА. Условие «узел принадлежит владельцу» — четыре подзапроса
через OR, и оно обязано стоять в ОБОИХ запросах. Разойдись они, и владелец
прочитал бы «показано 20 из 7» — число, которое невозможно, то есть экран,
которому нельзя верить. Поэтому условие лежит в одной строке `_own`, и тест
ниже требует, чтобы она шла и в страницу, и в итог.
"""
from __future__ import annotations

import os
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_source, app_html, js_function  # noqa: E402

HTML = app_html()


def _area() -> str:
    """Обработчик вместе с запросами рядом: сами запросы лежат в модульных
    строках (`_OVERLAPS_PAGE_SQL`), а не в теле — иначе сторож полноты
    порядка видел бы обрывок без SELECT вместо запроса."""
    src = api_source()
    i = src.index("    _OVERLAPS_OWN = ")
    return src[i:src.index("    # ── Compliance Hub ", i)]


def test_the_handler_pages_and_counts():
    body = _area()
    assert "LIMIT 20" not in body, "потолок остался числом в запросе"
    assert "LIMIT $2 OFFSET $3" in body, "страницы не берутся"
    assert "_list_limit(request" in body and "_list_offset(request" in body
    assert '"items"' in body and "_page_meta(offset," in body, (
        "ответ остался голым массивом — итогу некуда лечь")


def test_the_count_uses_the_same_owner_condition():
    """Одно условие на страницу и на итог: иначе «20 из 7»."""
    body = _area()
    assert body.count("{own}") == 2, (
        "условие владельца не одно на оба запроса — страница и итог "
        "разойдутся молча")
    assert "COUNT(*)" in body and "_safe_count(" in body


def test_a_broken_count_does_not_print_a_smaller_total():
    """`_safe_count` на сбое отдаёт 0 — такой «итог» печатать нельзя."""
    body = _area()
    assert "total = None" in body, (
        "сбой подсчёта напечатал бы «показано 20 из 0»")


def test_the_screen_asks_for_the_next_page():
    # Экран графа — три функции подряд (открытие, отрисовка пересечений,
    # «ещё»); после разбора монолита они живут в модуле главного скрипта,
    # поэтому каждая берётся по своим точным границам.
    body = js_function("openGraph") + "\n" + js_function("_graphOverlapsRender")
    assert "openGraphOverlapsMore()" in body, "кнопки «ещё» нет"
    assert "listOf(ov, 'items')" in body, (
        "экран читает только новый вид ответа — закэшированный остался бы пустым")
    assert "GRAPH_OV.length" in js_function("openGraphOverlapsMore"), (
        "следующая страница просится не от числа показанных строк")


def test_the_order_is_unambiguous():
    """Равный процент без добивки ключом перемешивает страницы."""
    body = _area()
    m = re.search(r"ORDER BY (.+?)\s*LIMIT \$2", body, re.S)
    assert m, "порядок не найден"
    order = " ".join(m.group(1).split())
    assert order.endswith("ao.id"), (
        f"порядок не кончается уникальным ключом: {order}")
