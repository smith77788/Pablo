"""Из отчёта рассылки — в саму переписку (круг 35, улучшение 10).

Доля ответов отвечает «сколько», а разговор ведут с людьми. Отчёт показывал
число и на этом заканчивался: кто ответил и где с ним говорить — нигде
(замысел 8: у числа должен быть путь к делу).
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


def test_запрос_ответивших_ограничен_владельцем_и_окном():
    assert "c.owner_id = $1" in cr._WHO_SQL and "m.owner_id = $1" in cr._WHO_SQL
    assert "l.status = 'sent'" in cr._WHO_SQL
    assert "INTERVAL '14 days'" in cr._WHO_SQL
    assert "LIMIT $3 OFFSET $4" in cr._WHO_SQL, "список обязан быть страничным"


@pytest.mark.asyncio
async def test_сбой_запроса_отличим_от_пустого_списка():
    class _Pool:
        async def fetch(self, *a, **k):
            raise RuntimeError("база недоступна")

    assert await cr.who_replied(_Pool(), 1, 2) is None


@pytest.mark.asyncio
async def test_пустые_имена_не_выдают_за_имя():
    class _Pool:
        async def fetch(self, *a, **k):
            return [{"tg_user_id": 5, "variant": None, "sent_at": None,
                     "username": "  ", "reply_at": None, "name": "   "}]

    got = await cr.who_replied(_Pool(), 1, 2)
    assert got[0]["name"] is None and got[0]["username"] is None


def test_ручка_отвечает_только_по_своей_кампании():
    body = _func(ROOT / "services" / "mini_app_dm.py", "dm_campaign_replies")
    assert "Unauthorized" in body and '_err("Не найдено", 404)' in body
    assert "WHERE id=$1 AND owner_id=$2" in body, "IDOR: чужая кампания — 404"
    assert "if items is None:" in body and "log.warning" in body, (
        "сбой расчёта нельзя отдавать как пустой список")


def test_список_живёт_в_уже_существующем_экране():
    js = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
    assert "replies:!!(q&&q.replies)" in js
    assert "if (_DMRL_Q.replies) return loadDmRepliesPage(p);" in js
    assert "function dmrOpenPeer(i)" in js and "openInboxWith(r.peer_user_id" in js
    assert "openDmLog({replies:true,title:'Кто ответил'})" in js
    html = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "s-dmreplies" not in html, "ради одного списка новый экран не заводим"
    assert "loadDmRepliesPage" not in html


def test_переписку_открывают_по_номеру_а_без_номера_говорят_прямо():
    js = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    assert "async function openInboxWith(peerId, name)" in js
    i = js.index("async function openInboxWith")
    body = js[i:i + 600]
    assert "if (!id)" in body and "нет номера" in body
    assert "openInboxThread(0)" in body
