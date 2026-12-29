"""Рейтинг: история позиций видна, и её НЕЧЕМ было наполнить.

РАЗРЫВ. Экран «Рейтинг» печатал текущую позицию и стрелку тренда, а две
ручки, на которых и то и другое держится, не звал никто:

  • `/api/miniapp/ranking/history/{keyword_id}` — полная история замеров.
    Свод отдаёт по 30 точек на ключ для графика, но открыть историю одного
    слова и прочитать её по замерам было нельзя;
  • `/api/miniapp/ranking/record` — запись замера вручную.

ПОПРАВКА (29.11.2026, в тот же день). Первая версия этого докстринга
утверждала: «автопроверки позиций в продукте НЕТ ни одной, значит
`search_rankings` оставалась пустой». Утверждение неверное, и получилось оно
из неполного grep'а — я искал вызовы `record_position` и нашёл только ручку,
а фоновая проверка пишет в `search_rankings` своим INSERT'ом:
`services/ranking_checker.py` поднимается из `main.py`
(`_resilient("ranking_checker", ranking_checker.run, pool, bot)`) и раз в час
обходит все активные ключи. Правило на будущее: «такого в продукте нет» —
утверждение о ВСЕЙ кодовой базе, и подтверждать его надо поиском по записи в
таблицу, а не по имени одной функции.

Зачем ручная запись нужна при живой автопроверке: обход требует СВОБОДНОГО
доверенного аккаунта (`_get_all_active_accounts` + `try_claim_account`), и у
владельца без аккаунтов или с занятым флотом ключ пропускается молча — warning
в журнал, на экран ничего. Плюс позицию, увиденную глазами в своём клиенте,
записать было нечем, а «бота не нашлось» — тем более.

Отдельная ловушка этого места: «бота в поиске не нашлось» — тоже замер, и
записывается он пустой позицией (`position: null`, `_classify` знает
'dropped'). Если такой замер не писать, провал виден не будет вовсе: в
истории останутся только удачные дни.

Проверка гоняет настоящие функции экрана через node — переписанная в тест
разметка проверяла бы тест, а не экран.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from tests.miniapp_source import js_function

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "mini_app" / "screens" / "ranking_history.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "ranking_engine.py").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", SRC)
    assert m, f"функция {name} не найдена"
    return m.group(0)


def _node(js: str):
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _render(rows: list, page: dict | None = None) -> str:
    js = (
        "let RKH_ROWS = " + json.dumps(rows) + ";\n"
        "let RKH_WORD = 'курсы английского';\n"
        "let RKH_PAGE = " + json.dumps(page) + ";\n"
        "let out = '';\n"
        "const esc = s => String(s === null || s === undefined ? '' : s);\n"
        "const ago = s => 'когда-то';\n"
        "const txt = (id, h) => { out = h; };\n"
        "const UI = {stats: a => '[stats ' + a.map(x => x.label + '=' + x.value)"
        ".join(';') + ']',\n"
        "            more: o => '[more shown=' + o.shown + ' total=' + o.total"
        " + ' maybe=' + o.maybeMore + ']'};\n"
        + _fn("_rkhRender")
        + "_rkhRender();\nconsole.log(JSON.stringify(out));"
    )
    return _node(js)


# ── Экран подключён и зовёт обе ручки ──────────────────────────────────────

def test_the_keyword_row_has_a_door_to_its_history():
    assert "rkHistory(" in js_function("renderRankingList"), "к истории позиций нет ни одной кнопки"
    assert '<script src="screens/ranking_history.js"></script>' in HTML, (
        "скрипт экрана не подключён — onclick упадёт на ReferenceError")
    # Кнопка стоит в строке слова, то есть у истории есть id, о котором спрашивают.
    row = js_function("renderRankingList")
    assert "rkHistory(${Number(k.id)}" in row, (
        "кнопка истории не в строке ключевого слова — непонятно, чья история")


def test_both_dead_routes_are_actually_called():
    assert "/api/miniapp/ranking/history/" in SRC
    assert "/api/miniapp/ranking/record" in SRC
    body = _fn("rkRecord")
    assert "'POST'" in body or '"POST"' in body
    assert "keyword_id" in body and "position" in body


def test_recording_refreshes_the_list_behind_the_modal():
    """Запись меняет текущую позицию и тренд — список за окном обязан обновиться."""
    body = _fn("rkRecord")
    assert "loadRanking()" in body, (
        "после замера список остался бы со старой позицией и старым трендом")


# ── «Не нашёлся» — это замер, а не отказ от замера ─────────────────────────

def test_not_found_is_recorded_as_an_empty_position():
    body = _fn("rkRecord")
    assert "notFound ? null : pos" in body, (
        "«не нашёлся» должно уходить пустой позицией: иначе провалы в историю "
        "не попадут вовсе")
    assert "askConfirm" in body, "пустой замер пишется без подтверждения"


def test_a_measurement_outside_the_search_results_is_refused():
    """Позиция — строка поиска, а не произвольное число."""
    body = _fn("rkRecord")
    assert "pos < 1" in body and "pos > 1000" in body


# ── Разметка истории ───────────────────────────────────────────────────────

def test_the_best_position_is_the_smallest_number():
    out = _render([
        {"position": 12, "checked_at": "2026-11-20T10:00:00+00:00"},
        {"position": 3, "checked_at": "2026-11-21T10:00:00+00:00"},
        {"position": 40, "checked_at": "2026-11-22T10:00:00+00:00"},
    ])
    assert "Лучшая=#3" in out, out
    assert "Худшая=#40" in out, out
    assert "Замеров=3" in out, out


def test_an_empty_position_does_not_become_the_best_one():
    """`null` в сравнении чисел — это ноль, то есть «лучшая позиция #0»."""
    out = _render([
        {"position": None, "checked_at": "2026-11-20T10:00:00+00:00"},
        {"position": 7, "checked_at": "2026-11-21T10:00:00+00:00"},
    ])
    assert "Лучшая=#7" in out, out
    assert "Худшая=#7" in out, out
    assert "не найден" in out, "пустой замер не показан — провал не виден"


def test_the_empty_state_says_measurements_do_not_appear_by_themselves():
    out = _render([])
    assert "не считается сама" in out or "не считается" in out, out
    assert "Записать замер" in out, "из пустого состояния замер не поставить"


# ── Ошибка записи читается по-русски ───────────────────────────────────────

def test_a_failed_record_does_not_show_the_database_text():
    """`error` этой функции печатается на экране владельцу."""
    body = ENGINE[ENGINE.index("async def record_position"):]
    body = body[:body.index("\ndef _classify")]
    assert '"error": str(e)' not in body and "'error': str(e)" not in body, (
        "текст исключения базы уходит на экран — владелец читает по-русски")
    assert "Не удалось записать замер позиции" in body


# ── Потолок истории назван ─────────────────────────────────────────────────

def test_the_history_says_how_many_measurements_are_behind_the_cap():
    """Шестьдесят замеров из двухсот на экране выглядят как все двести."""
    rows = [{"position": 5, "checked_at": "2026-11-20T10:00:00+00:00"}] * 60
    out = _render(rows, {"offset": 0, "limit": 60, "shown": 60,
                         "has_more": True, "total": 200})
    assert "total=200" in out, out
    assert "shown=60" in out, out


def test_without_a_total_the_screen_does_not_invent_one():
    """Счёт замеров не удался — пишем показанное, а не выдуманный итог."""
    rows = [{"position": 5, "checked_at": "2026-11-20T10:00:00+00:00"}] * 60
    out = _render(rows, {"offset": 0, "limit": 60, "shown": 60,
                         "has_more": True})
    assert "total=null" in out, out
    assert "maybe=true" in out, out


def test_more_actually_fetches_the_next_page():
    """«Показать ещё» обязано приносить СЛЕДУЮЩИЕ замеры, а не те же.

    Прежняя версия требовала роста самого потолка (`RKH_LIMIT`) и повторного
    вызова `rkHistory`. Так и было сделано, и так было НЕВЕРНО: на пределе
    ручки (365) кнопка оставалась и перестала что-либо менять, а замеры за
    потолком были недостижимы вовсе — это покраснило сторожа на весь слой
    (`tests/test_the_dm_journal_is_a_page_not_a_wall.py`). Поэтому проверяется
    свойство «пришла следующая страница», а не механизм, которым оно
    достигалось: смещение от числа уже показанных строк и доклейка.
    """
    body = _fn("rkhMore")
    assert "offset=" in body, "догрузка идёт без смещения"
    assert "RKH_ROWS.length" in body, (
        "смещение берётся не от числа уже показанных замеров")
    assert "RKH_ROWS.push" in body, (
        "страница не доклеивается — экран перекачивает всё с начала")
    assert "RKH_LIMIT" not in body, (
        "вернулось листание ростом собственного потолка")


def test_the_server_counts_the_total_honestly():
    ENGINE_SRC = (ROOT / "services" / "ranking_engine.py").read_text(encoding="utf-8")
    assert "async def count_position_history" in ENGINE_SRC
    body = ENGINE_SRC[ENGINE_SRC.index("async def count_position_history"):]
    body = body[:body.index("async def get_history_for_all")]
    assert "return None" in body, (
        "сбой счёта обязан давать None: ноль прочитался бы как «замеров нет»")
    # И скоуп владельца в самом запросе, а не в обработчике.
    assert "tk.owner_id = $2" in body
