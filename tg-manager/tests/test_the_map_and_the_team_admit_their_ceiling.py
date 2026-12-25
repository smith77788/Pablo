"""Карта сети и состав команды не выдают страницу за всё.

Оба списка отдавались с `LIMIT 50` прямо в запросе — потолком, которого
храповик потолков не видел (он знал только общую дверь `_list_limit`). Цена у
каждого своя, и обе настоящие:

* `/topology/nodes` — единственный источник признака «бот выключен»: у
  `/topology/links` этого поля нет, и выключенный бот рисуется на карте как
  рабочий, хотя по нему не идут ни рассылки, ни сценарии. При шестидесяти
  ботах десять последних в ответ не попадали вовсе, то есть обрезка гасила
  ровно то предупреждение, ради которого узлы и запрашиваются. Теперь потолок
  просторный, итог честный, а необрезанный остаток назван вслух: «состояние
  части сети неизвестно» — потому что «не знаем» нельзя показывать как
  «работает».

* `/channels/autoposts` — по этому списку владелец смотрит, ЧТО выйдет в
  каналы и чего выходить не должно; пятьдесят первая цепочка публикаций на
  экране не существовала, а остановить невидимое нельзя.

* `/team/members` — это управление доступом. Участник, не попавший в ответ,
  доступ сохраняет, а владелец его не видит и отозвать не может: пятьдесят
  первая строка становилась невидимой навсегда.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parent.parent
INFRA = (ROOT / "mini_app" / "screens" / "infra.js").read_text(encoding="utf-8")
ALOG = (ROOT / "mini_app" / "screens" / "action_log.js").read_text(encoding="utf-8")


def _code(src: str) -> str:
    return "\n".join(ln for ln in src.split("\n")
                     if not ln.lstrip().startswith("#"))


def test_the_map_counts_its_nodes():
    body = _code(api_function("topology_nodes"))
    assert "LIMIT 50" not in body, "потолок узлов снова прибит к пятидесяти"
    assert "_list_limit(request" in body
    assert '"channels_total"' in body and '"bots_total"' in body
    assert "_page_meta(" in body


def test_the_map_says_when_it_does_not_know():
    assert "/api/miniapp/topology/nodes?limit=1000" in INFRA, (
        "карта снова просит потолок по умолчанию")
    m = re.search(r"TOPO\.nodesCut = Math\.max\(0, _np\.total - _np\.shown\)", INFRA)
    assert m, "обрезку ответа карта больше не замечает"
    ins = INFRA[INFRA.index("function _topoInsights"):]
    ins = ins[:ins.index("\nfunction ")]
    assert "Состояние части сети неизвестно" in ins, (
        "о необрезанном остатке карта снова молчит — «не знаем» выдаётся за "
        "«работает»")
    assert "TOPO.nodesCut > 0" in ins


def test_the_team_list_is_paged():
    body = _code(api_function("team_members"))
    assert "LIMIT 50" not in body, "состав команды снова обрывается на 50-м"
    assert "LIMIT $2 OFFSET $3" in body
    assert "_list_limit(request, 50, 500)" in body
    assert '"total"' in body and "_page_meta(" in body
    # итог считается ТЕМ ЖЕ условием, что и список, иначе шапка и список
    # описывают разные наборы
    assert "COUNT(DISTINCT pu.user_id)" in body
    assert "workspace_members" in body.split("COUNT(DISTINCT pu.user_id)")[1]


def test_the_team_section_names_the_total():
    m = re.search(r"function _alRenderTeam\(\)\s*\{(.*?)\n\}", ALOG, re.DOTALL)
    assert m, "_alRenderTeam не найдена"
    body = m.group(1)
    assert "AL_MEMBERS_TOTAL" in body
    assert "Показано ${num(m.length)} из ${num(total)}" in body, (
        "обрезанный состав команды снова показывается как весь")
    # подпись молчит, когда резать нечего
    assert "total > m.length" in body
    assert "?limit=200" in ALOG


def test_the_autoposts_list_is_paged():
    body = _code(api_function("channel_autoposts"))
    assert "LIMIT 50" not in body, "автопостинг снова обрывается на пятидесятой цепочке"
    assert "_list_limit(request, 50, 500)" in body
    assert '"total"' in body and "_page_meta(" in body
    # итог считается ТЕМ ЖЕ условием, что список: одна строка `_where` на оба
    # запроса, иначе шапка и список описывают разные наборы
    assert body.count("_where") >= 3
    assert 'f"SELECT COUNT(*) {_where}"' in body
    # Запрос страницы — ОДИН литерал: SELECT, сортировка и сдвиг рядом. Хвост
    # отдельной строкой сторож листания читает как запрос без SELECT.
    assert "ORDER BY scheduled_for NULLS FIRST, id" in body
    assert "LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}" in body

    cm = (ROOT / "mini_app" / "screens" / "channel_manage.js").read_text(
        encoding="utf-8")
    # Экран больше не просит «побольше одной страницей»: потолок ручки 500, и
    # за ним цепочки владельцу не видно вовсе. Он ДОЛИСТЫВАЕТ смещением, то
    # есть потолок перестал быть стеной (14.12.2026).
    assert "/api/miniapp/channels/autoposts?limit=100&offset=" in cm
    assert "got.length" in cm, (
        "смещение берётся не из накопленных строк — долистывание вернёт "
        "ту же страницу")
    assert "Показано ${num(rows.length)} из ${num(total)}" in cm, (
        "обрезанный автопостинг снова показывается как весь")
