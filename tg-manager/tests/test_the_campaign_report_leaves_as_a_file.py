"""Отчёт кампании файлом (круг 35, улучшение 11).

Замысел 7: на каждую операцию — сообщение, CSV, PDF. На экране отчёт листают, а
работают с ним в таблице: вычистить мёртвые контакты, отдать коллеге, сверить с
рекламной площадкой.
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path

import pytest

from services import campaign_replies as cr

ROOT = Path(__file__).resolve().parents[1]
AT = datetime(2026, 12, 21, 7, 0, tzinfo=timezone.utc)


def _func(path: Path, name: str) -> str:
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError(name + " исчезла из " + path.name)


def test_столбец_ответа_не_выдаёт_незнание_за_нет():
    assert cr.csv_cell_reply("sent", True, AT) == "да"
    assert cr.csv_cell_reply("sent", True, None) == "нет"
    assert cr.csv_cell_reply("sent", False, None) == "неизвестно", (
        "у аккаунта без сбора входящих ответ неизвестен, а не отсутствует")
    assert cr.csv_cell_reply("blocked", True, None) == "не отправлено"


def test_строка_файла_собирается_целиком():
    rows = cr.csv_rows([{
        "tg_user_id": 42, "username": "@petya", "status": "sent",
        "error_msg": "", "variant": 1, "sent_at": AT, "reply_at": AT,
        "covered": True, "name": "Пётр",
    }])
    assert rows == [["Пётр", "@petya", "42", "sent", "", "B",
                     "21.12.2026 07:00", "да"]]
    assert len(cr.CSV_HEADER) == len(rows[0]), "шапка и строка обязаны совпадать"


def test_получатель_без_имени_и_ника_не_становится_пустой_строкой():
    rows = cr.csv_rows([{"tg_user_id": 0, "username": None, "status": "skip",
                         "error_msg": None, "variant": None, "sent_at": None,
                         "reply_at": None, "covered": False, "name": None}])
    assert rows[0][0] == "без имени" and rows[0][1] == "" and rows[0][2] == ""


def test_запрос_ограничен_владельцем_окном_и_потолком():
    assert "c.owner_id = $1" in cr._CSV_SQL and "m.owner_id = $1" in cr._CSV_SQL
    assert "INTERVAL '14 days'" in cr._CSV_SQL
    assert "LIMIT $3" in cr._CSV_SQL and cr.CSV_LIMIT >= 1000


@pytest.mark.asyncio
async def test_сбой_запроса_не_отдаёт_пустой_файл():
    class _Pool:
        async def fetch(self, *a, **k):
            raise RuntimeError("база недоступна")

    assert await cr.csv_for_campaign(_Pool(), 1, 2) is None


def test_ручка_отдаёт_файл_только_по_своей_кампании():
    body = _func(ROOT / "services" / "mini_app_dm.py", "dm_campaign_report_csv")
    assert "WHERE id=$1 AND owner_id=$2" in body and '_err("Не найдено", 404)' in body
    assert "if rows is None:" in body and "log.warning" in body
    assert "собирать нечего" in body, "пустой файл вместо объяснения — тупик"
    assert "_csv_resp(" in body
    src = (ROOT / "services" / "mini_app_dm.py").read_text("utf-8")
    assert '"/api/miniapp/dm_campaign/{campaign_id}/report.csv"' in src


def test_кнопка_есть_на_экране_отчёта():
    js = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
    assert "function dmrReportCsv()" in js and "report.csv" in js
    assert "dmrReportCsv()" in js and "Отчёт файлом (CSV)" in js
    assert "_DMR_ID == null" in js[js.index("function dmrReportCsv"):][:400]
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "dmrReportCsv" not in html


def test_обрезанный_файл_говорит_об_этом_в_себе():
    """Потолок файла не прячется: лишняя строка запроса — признак обрезки,
    и тогда последней строкой файла идёт пояснение."""
    row = ["Имя", "", "1", "sent", "", "", "", "да"]
    assert cr.cap_csv_rows([row] * 3, 3) == [row] * 3, "полный файл не трогаем"
    out = cr.cap_csv_rows([row] * 4, 3)
    assert out[:3] == [row] * 3 and len(out) == 4
    assert out[-1][0].startswith("Файл неполный: сохранены 3 ")
    assert len(out[-1]) == len(cr.CSV_HEADER), "пояснение не ломает столбцы"


def test_ручка_берёт_строку_сверх_потолка_и_помечает_обрезку():
    body = _func(ROOT / "services" / "mini_app_dm.py", "dm_campaign_report_csv")
    assert "limit=_cr.CSV_LIMIT + 1" in body
    assert "_cr.cap_csv_rows(rows, _cr.CSV_LIMIT)" in body
