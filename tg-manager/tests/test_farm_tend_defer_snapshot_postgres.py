"""A stale no-executor observation must not delay the edited resource."""
import os
import uuid
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import op_screen, resource_farm_ops as ops


@pytest.mark.asyncio
@pytest.mark.parametrize("change", (None, "editor", "owner", "backup", "state", "scheduled"))
async def test_tend_defers_only_the_observed_schedule(monkeypatch, change):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("needs test PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    owner = 680000000000000 + uuid.uuid4().int % 10000000000000
    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
        original = await pool.fetchrow(
            """INSERT INTO farm_resources
                   (owner_id,kind,status,tg_id,title,creator_acc_id,next_post_at,last_error)
               VALUES($1,'channel','ready',7,'offline fixture',71,now()-interval '1h','prior')
               RETURNING *""", owner)
        rid = original["id"]
        op_id = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params) "
            "VALUES($1,'farm_tend','running','{}') RETURNING id", owner)
        observed = original

        async def explain(_pool, uid, ids):
            nonlocal observed
            assert uid == owner and ids == [71]
            assignments = {
                "editor": "title='edited', updated_at=updated_at+interval '1m'",
                "owner": "owner_id=owner_id+1",
                "backup": "backup_acc_id=82",
                "state": "status='transferred'",
                "scheduled": "next_post_at=next_post_at+interval '5m'",
            }
            if change is not None:
                observed = await pool.fetchrow(
                    "UPDATE farm_resources SET " + assignments[change] + " WHERE id=$1 RETURNING *", rid)
            return {71: ("фиктивная причина", 6 * 3600.0)}

        monkeypatch.setattr(ops, "_accounts", AsyncMock(return_value=[]))
        monkeypatch.setattr(ops, "_why_unusable", explain)
        monkeypatch.setattr(ops, "_maintain", AsyncMock())
        post = AsyncMock(side_effect=AssertionError("external effect not allowed"))
        monkeypatch.setattr(ops, "_post_one", post)
        try:
            result = await ops.exec_tend(pool, None, op_id, owner, {})
            row = await pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", rid)
            assert result["status"] == "done" and result["ok"] == 0
            assert not result["notify_owner"]
            post.assert_not_awaited()
            assert result["tend_blockers"]["executor_unavailable"] == 1
            lines = op_screen.outcome({"lifecycle": "done", "op_type": "farm_tend"},
                                      executor_result=result)["lines"]
            if change:
                assert row == observed
                assert result["tend_issues"] == []
                assert not any("ресурсы отложены" in line for line in lines)
            else:
                assert row["next_post_at"] > original["next_post_at"]
                assert row["last_error"].startswith("Некем публиковать:")
                assert len(result["tend_issues"]) == 1
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", rid)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
