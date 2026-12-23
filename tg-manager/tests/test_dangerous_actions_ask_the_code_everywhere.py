"""Регрессия: код Infragram стоял только перед одной дверью из нескольких.

Что было сломано. Код Infragram (services/owner_guard) — вторая стена на случай,
когда чужой человек открыл Telegram владельца: перед удалением аккаунта и всех
данных мини-апп спрашивает код и шлёт владельцу сигнал. Но:

* бот удалял аккаунт, «мёртвые» и «истёкшие» аккаунты списком и все данные
  (/delete_my_data) без кода и без сигнала — тот, кто открыл Telegram, шёл в
  бот и обходил стену;
* массовое удаление в мини-аппе («удалить всех по фильтру») кода не спрашивало,
  хотя удаление одного аккаунта спрашивало.

Теперь бот при поставленном коде отправляет такие действия в мини-апп (код в
чат не просим: он остался бы в переписке), а сигнал владельцу уходит со всех
дверей. Массовое удаление в мини-аппе спрашивает код, как одиночное.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _calls_in(rel: str, fn: str) -> list[str]:
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == fn:
            return [ast.unparse(n.func) for n in ast.walk(node) if isinstance(n, ast.Call)]
    raise AssertionError(f"{rel}: {fn} не найден")


@pytest.mark.parametrize("rel,fn", [
    ("bot/handlers/accounts.py", "cb_remove_confirm"),
    ("bot/handlers/accounts.py", "cb_purge_expired_confirm"),
    ("bot/handlers/accounts.py", "cb_del_dead_accounts_do"),
    ("bot/handlers/my_data.py", "cmd_delete_my_data"),
])
def test_bot_dangerous_handlers_go_through_the_code_gate(rel, fn):
    calls = _calls_in(rel, fn)
    assert "danger_gate.refused" in calls, f"{rel}:{fn} удаляет без кода Infragram"


async def test_gate_refuses_when_the_owner_has_a_code(monkeypatch):
    from bot.utils import danger_gate
    from services import owner_guard

    monkeypatch.setattr(owner_guard, "get_state", AsyncMock(return_value={"has_pin": True}))
    cb = SimpleNamespace(data="x", message=SimpleNamespace(answer=AsyncMock()),
                         answer=AsyncMock())
    assert await danger_gate.refused(object(), 42, cb) is True
    text = cb.answer.await_args.args[0]
    assert "код" in text and "мини-апп" in text


async def test_gate_lets_through_without_a_code(monkeypatch):
    from bot.utils import danger_gate
    from services import owner_guard

    monkeypatch.setattr(owner_guard, "get_state", AsyncMock(return_value={"has_pin": False}))
    msg = SimpleNamespace(answer=AsyncMock())
    assert await danger_gate.refused(object(), 42, msg) is False
    msg.answer.assert_not_awaited()


async def test_bulk_delete_by_filter_asks_the_code(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from services import mini_app_accounts, mini_app_api, owner_guard

    pool = AsyncMock()
    pool.execute.return_value = "DELETE 2"
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42)
    monkeypatch.setattr(mini_app_api, "_safe_fetch",
                        AsyncMock(return_value=[{"id": 5}, {"id": 6}]))
    monkeypatch.setattr(owner_guard, "get_state", AsyncMock(
        return_value={"has_pin": True, "failed_attempts": 0, "locked_until": None}))
    app = web.Application()
    mini_app_accounts.setup_routes(app, pool)
    route = next(r for r in app.router.routes()
                 if r.resource.canonical == "/api/miniapp/accounts/mass")
    req = make_mocked_request("POST", route.resource.canonical)
    req.json = AsyncMock(return_value={"op": "delete", "account_ids": [5, 6]})
    resp = await route.handler(req)
    assert resp.status == 403, resp.text
    assert json.loads(resp.text).get("need_pin") is True
    assert not any("DELETE FROM tg_accounts" in str(c.args[0])
                   for c in pool.execute.await_args_list), "аккаунты удалены без кода"
