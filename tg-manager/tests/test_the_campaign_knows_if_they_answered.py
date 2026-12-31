"""Отвечают ли на рассылку (круг 35, улучшение 7).

Отчёт кампании знал только судьбу отправки. Ответил ли кто-нибудь — не знал
никто, хотя ради ответов рассылку и запускают (BACKLOG, пункт 3).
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


def test_процент_считают_только_от_измеримых():
    assert cr.share(10, 100) == 10.0
    assert cr.share(3, 3) is None, "1 ответ из 3 — это не 33%, это ничего"
    assert cr.share(0, 100) == 0.0
    assert cr.share(5, 0) is None


def test_неизвестное_не_выдают_за_молчание():
    txt = cr.note(sent=100, replied=5, unknown=60)
    assert "5 из 40" in txt
    assert "60" in txt and "неизвестен" in txt, (
        "60 отправок без сбора входящих нельзя считать «не ответили»")


def test_совсем_без_сбора_входящих_говорят_прямо():
    txt = cr.note(sent=50, replied=0, unknown=50)
    assert "не видны" in txt and "0 из" not in txt


def test_без_отправок_не_врут_про_ноль_ответов():
    assert cr.note(sent=0, replied=0, unknown=0) == "Отправок ещё не было."


def test_запрос_ограничен_владельцем_и_окном():
    assert "c.owner_id = $1" in cr._SQL
    assert "m.owner_id = $1" in cr._SQL
    assert "m.msg_date > s.sent_at" in cr._SQL
    assert "INTERVAL '14 days'" in cr._SQL
    assert "l.status = 'sent'" in cr._SQL, "не дошедшее ответом не мерят"


@pytest.mark.asyncio
async def test_сбой_запроса_не_роняет_отчёт():
    class _Pool:
        async def fetchrow(self, *a, **k):
            raise RuntimeError("база недоступна")

    assert await cr.for_campaign(_Pool(), 1, 2) is None


def test_отчёт_и_экран_молчат_когда_посчитать_не_вышло():
    body = _func(ROOT / "services" / "mini_app_dm.py", "dm_campaign_report")
    assert '**({"replies": replies} if replies else {})' in body, (
        "ключ при сбое означал бы «ответов нет»")
    js = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
    assert "function _dmrRepliesHtml(r)" in js and "_dmrRepliesHtml(d.replies)" in js
    assert "if (!r || !Number(r.sent || 0)) return '';" in js
    assert "r.share === null || r.share === undefined" in js, (
        "процента может не быть — тогда прочерк, а не ноль"
    )
    assert "_dmrRepliesHtml" not in (ROOT / "mini_app" / "index.html").read_text("utf-8")
