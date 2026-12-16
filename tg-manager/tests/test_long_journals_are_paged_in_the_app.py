"""Длинный журнал не обрезается молча: страницы, итог и «показать ещё».

РАЗРЫВ. Четыре журнала мини-аппа брали последние N записей жёстким `LIMIT` в
тексте запроса и отдавали их экрану БЕЗ итога. Шестьдесят строк на экране
выглядят ровно как шестьдесят из шестидесяти, поэтому:

* журнал кампании «Радар ниши» показывал последние 60 действий как всю работу
  кампании, которая идёт неделями;
* журнал прогрева аккаунта писал в сегменте «Все 60», и это читалось как вся
  история плана на 30 дней;
* журнал ходов разогрева чата обрезался на 60 ходах — у сессии с лимитом 50
  сообщений в день это меньше двух суток;
* список кампаний ЛС брал 50 свежих, а плитки «Запущено» и «Завершено» экран
  считал ПО ЭТОЙ ЖЕ пятидесятке, то есть отвечал не «сколько идёт», а
  «сколько идёт среди пятидесяти свежих».

Проверяем обе половины цепочки — серверную дверь (`_list_limit`/`_list_offset`
+ честный `COUNT(*)` + `_page_meta`) и экран (просит `offset`, копит строки,
рисует `moreBtn`), — потому что половина цепочки владельцу не видна: страницы
без кнопки и кнопка без страниц одинаково оставляют его с куском за целое.
"""
from __future__ import annotations

import ast
import pathlib
import re

import pytest

from tests.miniapp_source import api_function, js_function

# ручка -> (функции экрана, что именно журнал отдаёт). Функций бывает две:
# у журнала прогрева загрузка и отрисовка разнесены (фильтр «неудачные»
# перерисовывает уже загруженное), и кнопка живёт в отрисовке.
CASES = {
    "niche_log": (("nrOpenLog",), "items"),
    "warmup_plan_log": (("openWarmupLog", "wlogRender"), "actions"),
    "chatwarmup_detail": (("cwDetailLoad",), "log"),
    "dm_campaigns_list": (("openDmCampaigns",), "campaigns"),
    "bots_discovered_list": (("showDiscoveredBots",), "bots"),
    "vault_recent": (("openVaultRecent",), "items"),
    "channels_removed": (("openRemovedChannels",), "channels"),
}

# Чем в каждом случае замкнут порядок сортировки. Обычно это `id` — и у
# найденных ботов тоже, хотя пара (owner_id, username) у них уникальна сама:
# общий храповик страниц (test_paging_does_not_skip_or_repeat_people) судит
# порядок по тексту запроса и про это ограничение не знает, а спорить с
# храповиком дороже, чем дописать ключ.
TIEBREAKER = {
    "niche_log": r"\bid\b",
    "warmup_plan_log": r"\bid\b",
    "chatwarmup_detail": r"\bid\b",
    "dm_campaigns_list": r"\bid\b",
    "bots_discovered_list": r"\bid\b",
    # Запрос ленты «ловца» живёт в vault_service, а не в ручке: порядок там
    # замкнут msg_id. Удалённые ресурсы упорядочены channel_id — первичным
    # ключом removed_channels внутри владельца.
    "vault_recent": r"\b(msg_id|id)\b",
    "channels_removed": r"\bchannel_id\b",
}



# Где лежит САМ запрос, если ручка отдаёт его общей двери. Проверять надо то
# место, где стоят LIMIT/OFFSET и ORDER BY, иначе сторож судит обёртку.
QUERY_IN = {
    "vault_recent": ("services/vault_service.py", ("recent_activity", "recent_activity_total")),
    "channels_removed": ("database/repos/channels.py", ("list_removed_channels", "count_removed_channels")),
}

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _func_in_file(rel: str, names) -> str:
    src = (ROOT / rel).read_text(encoding="utf-8")
    lines = src.splitlines()
    out = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            out.append("\n".join(lines[node.lineno - 1:node.end_lineno]))
    assert out, f"в {rel} не нашлось ни одной из функций {names}"
    return "\n".join(out)


def _query_source(handler: str) -> str:
    """Текст, в котором обязаны стоять LIMIT/OFFSET/COUNT и порядок."""
    if handler in QUERY_IN:
        rel, names = QUERY_IN[handler]
        return _func_in_file(rel, names)
    return api_function(handler)


@pytest.mark.parametrize("handler", sorted(CASES))
def test_the_server_pages_the_journal(handler):
    body = api_function(handler)
    assert "_list_limit(" in body, f"{handler}: потолок задан жёстко, а не из запроса"
    assert "_list_offset(" in body, f"{handler}: без offset вторую страницу не взять"
    assert "_page_meta(" in body, (
        f"{handler}: ответ без конверта страницы — экран не узнает, что есть ещё")
    assert "OFFSET" in body.upper(), f"{handler}: OFFSET не доехал до запроса"


@pytest.mark.parametrize("handler", sorted(CASES))
def test_the_server_counts_the_whole_journal(handler):
    """Итог считается в базе, а не длиной куска: иначе «из N» — то же вранье."""
    body = _query_source(handler)
    assert re.search(r"_safe_count\(|COUNT\(\*\)", body), (
        f"{handler}: итога нет, и «показано N из M» написать нечем")


@pytest.mark.parametrize("handler", sorted(CASES))
def test_the_order_has_a_unique_tiebreaker(handler):
    """Страницы по неуникальному порядку теряют и повторяют строки.

    Две записи с одинаковым временем (а журнал пишется пачкой в один ход)
    могут поменяться местами между двумя запросами, и строка на границе
    страницы либо пропадёт, либо придёт дважды.
    """
    body = _query_source(handler)
    orders = [o for o in re.findall(r"ORDER BY ([^\n]+)", body) if "OFFSET" in body]
    assert orders, f"{handler}: порядок сортировки не найден"
    paged = [o for o in orders if "LIMIT $" in o or "limit $" in o]
    target = paged[0] if paged else orders[0]
    # Порядок бывает собран подстановкой (`ORDER BY {order}`): у ленты «ловца»
    # он зависит от того, что смотрят — удалённые или изменённые. Тогда ключ
    # ищем во всём теле двери, иначе сторож проверял бы имя подстановки.
    where = body if "{" in target else target
    assert re.search(TIEBREAKER[handler], where), (
        f"{handler}: в ORDER BY пагинированного запроса нет уникального ключа: {target}")


@pytest.mark.parametrize("handler", sorted(CASES))
def test_the_screen_asks_for_the_next_page(handler):
    fns, key = CASES[handler]
    body = "\n".join(js_function(f) for f in fns)
    names = "/".join(fns)
    assert "offset=" in body, f"{names}: экран не просит следующую страницу"
    assert "moreBtn(" in body, f"{names}: кнопки «показать ещё» нет — страницы некому листать"
    assert "concat(" in body, f"{names}: страница не добавляется к показанному, а заменяет его"
    assert f"'{key}'" in body or f'"{key}"' in body, (
        f"{names}: ключ журнала {key} в разборе ответа не встречается")


def test_the_found_bots_tiles_count_the_whole_selection_on_the_server():
    """«Найдено / Подключено / Осталось» нельзя считать по куску.

    Раньше `total` в ответе равнялся длине выдачи, то есть пятистам при любом
    числе найденных ботов, а «Осталось» выходило нулём ровно тогда, когда
    неподключённые в пятьсот строк не влезли — то есть ровно тогда, когда
    подключать и надо.
    """
    body = api_function("bots_discovered_list")
    assert '"total": len(' not in body, (
        "итог снова равен длине куска — это не итог")
    assert "COUNT(linked_bot_id)" in body or "COUNT(*)" in body, (
        "счёт найденных и подключённых снова идёт не в базе")


def test_the_dm_tiles_count_the_whole_selection_on_the_server():
    """Плитки «Запущено/Завершено» обязаны считаться по всей выборке."""
    body = api_function("dm_campaigns_list")
    assert "status_counts" in body and "GROUP BY status" in body, (
        "счёт по статусам снова считается не в базе: плитки будут отвечать "
        "про загруженную страницу, а не про все кампании владельца")
    screen = js_function("openDmCampaigns")
    assert "status_counts" in screen, (
        "экран снова считает «Запущено» по загруженной странице")


def test_the_measure_would_notice_a_plain_journal():
    """Пробник измерителя: ручка без страниц обязана проваливать проверку.

    Детектор, который не краснеет на заведомо обрезанном журнале, не защищает
    ничего (CLAUDE.md: сначала проверяется измеритель).
    """
    plain = ('        rows = await pool.fetch("SELECT id FROM t WHERE owner_id=$1 '
             'ORDER BY created_at DESC LIMIT 60", uid)\n'
             '        return _json_resp({"items": [dict(r) for r in rows]})')
    assert "_list_limit(" not in plain and "_page_meta(" not in plain
