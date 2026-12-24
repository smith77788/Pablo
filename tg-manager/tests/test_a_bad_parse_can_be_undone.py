"""Аудиторию неудачного разбора можно убрать.

`parser.delete_audience` была написана, умела удалять по прогону и по
источнику — и не вызывалась НИ ОТКУДА: ни ручки мини-аппа, ни кнопки в боте.
То есть разбор не той группы (или не того режима) оставался в
`parsed_audiences` навсегда.

Цена не в мусоре, а в том, что эта таблица — источник целей: по ней считают
аудиторию инвайта (`mini_app_invite`) и рассылки ЛС (`mini_app_dm`). Один
мусорный прогон молча портил выбор аудитории у КАЖДОЙ следующей массовой
операции, и починить это владелец не мог ничем.

Удаление необратимо, поэтому форма узкая: только свой прогон, только по
конкретному run_id (не «почистить всё»), идущий прогон не трогаем, а экран
спрашивает подтверждение с числом людей.
"""
from __future__ import annotations

import re
from pathlib import Path
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "services" / "mini_app_parser.py").read_text(encoding="utf-8")
HTML = miniapp_source()


def _handler() -> str:
    m = re.search(r"async def parsed_audience_delete\(request.*?\n(.*?)\n    async def ",
                  SRC, re.DOTALL)
    assert m, "parsed_audience_delete не найден"
    return m.group(1)


def test_route_is_registered_and_in_the_snapshot():
    assert ('add_post("/api/miniapp/parser/audience/delete", parsed_audience_delete)'
            in SRC)
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "POST /api/miniapp/parser/audience/delete" in snap, (
        "слепок маршрутов не обновлён в том же коммите")


def test_only_your_own_finished_run_can_be_dropped():
    body = _handler()
    # владение прогоном проверяется ЗАПРОСОМ, а не доверием к телу
    assert "FROM parser_runs WHERE id=$1 AND owner_id=$2" in body
    assert "404" in body
    # идущий прогон не трогаем: он продолжит писать строки
    assert "running" in body and "pending" in body and "409" in body
    # удаление идёт через единственную дверь движка, а не своим DELETE
    assert "delete_audience(pool, uid, run_id=run_id)" in body
    assert "DELETE FROM" not in body, "в обработчике появился свой DELETE"
    # «почистить всё» с экрана невозможно: run_id обязателен
    assert 'return _err("Укажите прогон парсинга", 400)' in body


def test_the_engine_scopes_the_delete_by_owner():
    eng = (ROOT / "services" / "parser.py").read_text(encoding="utf-8")
    m = re.search(r"async def delete_audience\(.*?\n(.*?)(?=\nasync def |\Z)", eng,
                  re.DOTALL)
    assert m, "delete_audience не найдена"
    for q in re.findall(r"DELETE FROM parsed_audiences WHERE ([^\"]+)", m.group(1)):
        assert "owner_id=$1" in q, q


def test_the_screen_asks_before_it_deletes():
    m = re.search(r"async function dropParseAudience\(([^)]*)\)\s*\{(.*?)\n\}",
                  HTML, re.DOTALL)
    assert m, "dropParseAudience не найдена"
    body = m.group(2)
    assert "askConfirm" in body, "необратимое удаление без подтверждения"
    # в подтверждении названо число людей, а не только слово «аудитория»
    assert "num(n)" in body
    assert "/api/miniapp/parser/audience/delete" in body
    assert "run_id" in body
    # после удаления список перечитывается, иначе экран показывает старое число
    assert "loadParserRuns()" in body


def test_the_button_exists_only_where_there_is_something_to_drop():
    assert "dropParseAudience(${r.id}" in HTML, "кнопки в списке прогонов нет"
    row = HTML[HTML.index("dropParseAudience(${r.id}") - 400:
               HTML.index("dropParseAudience(${r.id}")]
    assert "r.total_saved>0" in row, (
        "кнопка показывается у прогона, который никого не сохранил — "
        "обещание без содержания")
    assert "r.status!=='running'" in row
