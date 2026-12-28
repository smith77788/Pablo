"""Плитка счётчика не печатает «[object Object]» и не врёт нулём.

Найдено живым рендером (`deploy/scripts/render_miniapp.mjs sweep`), а не
глазами: экран «Схемы и экземпляры сетей» печатал «Схемы
[object Object],[object Object]», а страница позиций каналов — «1–25 из
undefined».

Два разных дефекта за одной находкой:

1. Общая плитка `UI.stats` печатала ЛЮБОЕ значение через `uiEsc`, поэтому
   объект или массив превращался в «[object Object]». Для владельца это не
   «нет данных», а поломка. Теперь непримитив считается отсутствием данных.

2. Куда важнее: экран читал `s.nodes` / `s.edges`, а сервер
   (`network_builder.get_network_stats`) отдаёт `total_nodes` / `total_edges`.
   Плитки «Узлы» и «Связи» показывали НОЛЬ при любой реальной сети — и ноль
   здесь не «пусто», а неверное число, по которому владелец решал, что связка
   не развернулась.

3. И третье, из того же замера: `из ${p.total}` печатало «из undefined».
   Общий конверт страницы (`_page_meta`) НАМЕРЕННО не кладёт total, когда
   счёт по всей выборке дорог. Неизвестный итог не выдумывают и не выдают за
   ноль — его просто не обещают.
"""
from __future__ import annotations

import re

from tests.miniapp_source import js_function, miniapp_html, py_function, screen_files

ROOT_HTML = miniapp_html()


def _screen(name: str) -> str:
    for p in screen_files():
        if p.name == name:
            return p.read_text(encoding="utf-8")
    raise AssertionError(f"экран {name} не найден")


def test_the_shared_tile_treats_an_object_as_no_data():
    kit = _screen("ui_kit.js")
    m = re.search(r"const empty = value === null[\s\S]{0,200}?;", kit)
    assert m, "в плитке нет проверки пустого значения — она переехала"
    assert "typeof value !== 'string'" in m.group() and "'number'" in m.group(), (
        "плитка снова печатает любое значение: объект уйдёт на экран как "
        "«[object Object]»")


def test_the_network_tiles_read_the_fields_the_server_sends():
    body = py_function("services/network_builder.py", "get_network_stats")
    assert body, "сводка сетей не найдена"
    sent = set(re.findall(r"'(\w+)':", body))
    assert {"total_nodes", "total_edges"} <= sent, (
        f"сервер отдаёт другие поля: {sorted(sent)} — проверьте экран схем")
    screen = _screen("net_schemes.js")
    for field in ("total_nodes", "total_edges"):
        assert field in screen, (
            f"экран схем не читает {field}: плитка покажет ноль при живой сети")


def test_a_pager_does_not_promise_an_unknown_total():
    body = js_function("loadChannelRanks")
    assert body, "страница позиций каналов не найдена"
    # Комментарии снимаем: разбор дефекта В КОММЕНТАРИИ цитирует ту самую
    # строку, и сторож краснел бы на объяснении собственной правки.
    code = re.sub(r"//[^\n]*", "", body)
    assert "из ${p.total}" not in code, (
        "страница снова печатает «из undefined»: общий конверт страницы не "
        "обязан класть total")
    assert "p.total!=null" in code.replace(" ", ""), (
        "итог печатается без проверки — неизвестный total снова станет "
        "«undefined»")


def test_the_page_envelope_really_may_omit_the_total():
    """Самопроверка: правило выше нужно только потому, что total необязателен."""
    body = py_function("services/mini_app_api.py", "_page_meta")
    assert "if total is not None" in body, (
        "конверт страницы теперь всегда кладёт total — тогда проверки на "
        "экранах можно пересмотреть, но сначала проверьте ВСЕ списки")
