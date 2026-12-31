"""Доля ответов прямо в списке кампаний (круг 35, улучшение 12).

Кампании сравнивают в списке, а не открывая отчёт каждой по очереди. Список
показывал «отправлено» и «не дошло» — то есть работу, а не результат.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from services import campaign_replies as cr

ROOT = Path(__file__).resolve().parents[1]


def _func(path: Path, name: str) -> str:
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError(name + " исчезла из " + path.name)


def test_страница_списка_считается_одним_запросом():
    assert "ANY($2::bigint[])" in cr._MANY_SQL, (
        "запрос на строку превратил бы список в полсотни запросов")
    assert "c.owner_id = $1" in cr._MANY_SQL and "l.status = 'sent'" in cr._MANY_SQL
    assert "INTERVAL '14 days'" in cr._MANY_SQL


@pytest.mark.asyncio
async def test_пустой_список_кампаний_в_базу_не_ходит():
    class _Pool:
        async def fetch(self, *a, **k):
            raise AssertionError("запроса быть не должно")

    assert await cr.for_many(_Pool(), 1, []) == {}


@pytest.mark.asyncio
async def test_сбой_запроса_не_ломает_список():
    class _Pool:
        async def fetch(self, *a, **k):
            raise RuntimeError("база недоступна")

    assert await cr.for_many(_Pool(), 1, [1, 2]) == {}


def test_ручка_добавляет_долю_только_когда_она_посчитана():
    body = _func(ROOT / "services" / "mini_app_api.py", "dm_campaigns_list")
    assert "_cr.for_many(pool, uid, [r[\"id\"] for r in rows])" in body
    assert 'if _rr and _rr.get("share") is not None:' in body, (
        "ключ без доли экран прочитал бы как ноль процентов")


def test_экран_молчит_без_доли():
    js = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
    assert "function _dmReplyTxt(c)" in js and "${replyTxt}" in js
    body = js[js.index("function _dmReplyTxt"):][:400]
    assert "c.reply_share === null || c.reply_share === undefined" in body, (
        "доли может не быть — тогда строки нет, а не ноль процентов")
    assert "% ответов из" in body
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "_dmReplyTxt" not in html
