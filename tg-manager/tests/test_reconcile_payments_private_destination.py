"""The admin billing report must stay in that admin's direct bot DM."""
import ast
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as N
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.fixture
def command(monkeypatch):
    # Load the production handler body without initializing the real bot/router.
    path = Path(__file__).resolve().parents[1] / "bot/handlers/admin.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    fn = next(node for node in tree.body
              if isinstance(node, ast.AsyncFunctionDef) and node.name == "cmd_reconcile_payments")
    fn.decorator_list = []
    session_created = Mock()
    reconcile = AsyncMock(return_value={
        "found": 2, "active": 1, "applied": 0, "failed": 0, "eligible": 0, "preserved": 1,
        "sample": [{"user_id": 209, "plan": "fixture-plan", "expires_at": "2000-01-01", "payments": 1}],
    })

    @asynccontextmanager
    async def client_session():
        session_created()
        yield object()

    services = ModuleType("services")
    services.payment_recovery = N(reconcile=reconcile)
    monkeypatch.setitem(sys.modules, "services", services)
    env = {
        "Message": object, "asyncpg": N(Pool=object), "aiohttp": N(ClientSession=client_session),
        "_is_admin": lambda uid: uid == 101, "owner_error": lambda exc: "fixture error",
        "terminal_kb": lambda: None,
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), "exec"), env)
    return env[fn.name], session_created, reconcile


@pytest.mark.parametrize("kind,chat_id,uid,is_bot,business,date,text", [
    ("group", -11, 101, False, None, None, "/reconcile_payments"),
    ("supergroup", -12, 101, False, None, None, "/reconcile_payments apply"),
    ("channel", -13, 101, False, None, None, "/reconcile_payments"),
    ("private", 102, 101, False, None, None, "/reconcile_payments"),
    ("private", 101, 101, False, "fixture-business", None, "/reconcile_payments"),
    ("private", 101, 101, False, None, 0, "/reconcile_payments"),
    ("private", 101, 101, True, None, None, "/reconcile_payments"),
    ("private", 102, 102, False, None, None, "/reconcile_payments"),
    ("private", 101, None, False, None, None, "/reconcile_payments"),
])
def test_non_private_non_admin_or_inaccessible_fails_before_reconciliation(
    command, kind, chat_id, uid, is_bot, business, date, text,
):
    handler, session, reconcile = command
    message = N(from_user=N(id=uid, is_bot=is_bot) if uid is not None else None,
                chat=N(type=kind, id=chat_id), date=date, business_connection_id=business,
                text=text, answer=AsyncMock())

    asyncio.run(handler(message, object(), object()))

    session.assert_not_called()
    reconcile.assert_not_awaited()
    message.answer.assert_not_awaited()


@pytest.mark.parametrize("suffix,dry_run", [("", True), (" apply", False)])
def test_admin_own_private_chat_preserves_existing_mode(command, suffix, dry_run):
    handler, session, reconcile = command
    message = N(from_user=N(id=101, is_bot=False), chat=N(type="private", id=101),
                date=None, business_connection_id=None,
                text="/reconcile_payments" + suffix, answer=AsyncMock())
    pool, bot = object(), object()

    asyncio.run(handler(message, pool, bot))

    session.assert_called_once()
    reconcile.assert_awaited_once()
    assert reconcile.await_args.args[:2] == (pool, bot)
    assert reconcile.await_args.kwargs == {"dry_run": dry_run}
    assert message.answer.await_count == 2
    assert "fixture-plan" in message.answer.await_args.args[0]
