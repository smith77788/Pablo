"""Test the stop branch without opening a Telegram client or running an invite."""
import ast
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.asyncio
async def test_no_verified_admin_response_stops_with_explicit_error():
    source = (ROOT / "services/op_worker.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    worker = next(node for node in tree.body
                  if isinstance(node, ast.AsyncFunctionDef) and node.name == "_exec_mass_invite")
    branches = [node for node in ast.walk(worker) if isinstance(node, ast.If)
                and ast.unparse(node.test) == "_promoter is None and _admin_probe_ok"]
    assert len(branches) == 1
    unknown, = branches[0].orelse
    assert ast.unparse(unknown.test) == "_promoter is None"
    module = ast.parse("async def branch():\n    return 'continued'")
    module.body[0].body[0:0] = unknown.body
    journal, pool = AsyncMock(), object()
    scope = {"pool": pool, "op_id": 1665, "_journal_write": journal}
    exec(compile(ast.fix_missing_locations(module), "invite_unknown_admin", "exec"), scope)
    result = await scope["branch"]()
    assert result["status"] == "failed"
    assert "Права администратора не подтверждены" in result["summary"]
    journal.assert_awaited_once()
    assert "'promote','error'" in journal.await_args.args[1]
    assert journal.await_args.args[2:] == (1665, result["summary"])


def test_batch_copy_is_a_plan_and_promotion_log_is_not_readback():
    html = (ROOT / "mini_app/index.html").read_text(encoding="utf-8")
    field = html[html.index('for="massInviteBatch"'):html.index('id="massInviteMax"')]
    assert "Плановый размер батча" in field
    assert "не число отправленных или подтверждённых" in field
    source = (ROOT / "services/op_worker.py").read_text(encoding="utf-8")
    assert "Это ответ на назначение, а не отдельное подтверждение фактических прав." in source
