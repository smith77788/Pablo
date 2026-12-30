"""«На рассылку не отвечают» в Итогах (круг 35, улучшение 9).

Долю ответов показывает отчёт кампании (улучшение 7), но в отчёт заходят после
запуска, а флот тратится каждый час. Нулевая доля при достаточном числе
измеримых отправок — это не молчание аудитории, а текст, который не работает.
"""
from __future__ import annotations

import ast
from pathlib import Path

from services import campaign_replies as cr

ROOT = Path(__file__).resolve().parents[1]


def _func(path: Path, name: str) -> str:
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError(name + " исчезла из " + path.name)


def test_мало_измеримых_отправок_не_повод_для_тревоги():
    assert cr.silent_of([{"campaign_id": 1, "name": "A", "measured": 3, "replied": 0}]) == [], (
        "ноль ответов из трёх — это отсутствие данных, а не молчание аудитории")


def test_молчаливые_кампании_идут_худшей_первой():
    out = cr.silent_of([
        {"campaign_id": 1, "name": "Тёплая", "measured": 100, "replied": 2},
        {"campaign_id": 2, "name": "Холодная", "measured": 200, "replied": 0},
        {"campaign_id": 3, "name": "Рабочая", "measured": 100, "replied": 30},
    ])
    assert [c["campaign_id"] for c in out] == [2, 1], "рабочая кампания в тревогу не попадает"
    assert out[0]["share"] == 0.0 and out[1]["share"] == 2.0


def test_кампания_без_названия_не_показывается_пустой():
    out = cr.silent_of([{"campaign_id": 9, "name": "   ", "measured": 50, "replied": 0}])
    assert out[0]["name"] == "Без названия"


def test_запрос_ограничен_владельцем_периодом_и_окном():
    assert "c.owner_id = $1" in cr._SILENT_SQL and "m.owner_id = $1" in cr._SILENT_SQL
    assert "$2::int * interval '1 day'" in cr._SILENT_SQL
    assert "INTERVAL '14 days'" in cr._SILENT_SQL
    assert "l.status = 'sent'" in cr._SILENT_SQL


def test_итоги_ведут_в_кампании_и_считают_тем_же_сервисом():
    body = _func(ROOT / "services" / "mini_app_dashboard.py", "_blk19")
    assert "campaign_replies.silent(pool, uid)" in body
    assert '"campaign_silent"' in body and '"screen": "dm_campaigns"' in body
    assert "log.warning" in body, "сбой блока не должен ронять Итоги"
    js = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text("utf-8")
    assert "dm_campaigns: () => (typeof openDmCampaigns === 'function')" in js
    assert "'campaign_silent'" in js, "карточка относится к деньгам, а не к технике"
