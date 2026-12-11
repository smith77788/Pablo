"""Startup selection may not admit a queued, paused or approval-held send."""

import json
import os
from unittest.mock import Mock

import asyncpg
import pytest


DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.asyncio
OWNER = 818_260_130
BOT = 818_260_131


@pytest.mark.skipif(not DSN, reason="requires isolated PostgreSQL")
@pytest.mark.parametrize(
    "case,op_type,op_status,child_status,flags,expected",
    [
        ("scheduled", "run_broadcast", "pending", "pending", {"future": True}, False),
        ("future-running", "run_broadcast", "running", "running", {"future": True}, False),
        ("awaiting-admission", "run_broadcast", "pending", "pending", {}, False),
        ("waiting-approval", "run_broadcast", "waiting_approval", "pending", {}, False),
        ("approval-flag", "run_broadcast", "running", "running", {"approval": True}, False),
        ("paused", "run_broadcast", "paused", "running", {}, False),
        ("pause-flag", "run_broadcast", "running", "running", {"pause": True}, False),
        ("cancelled", "run_broadcast", "cancelled", "running", {}, False),
        ("linked-not-started", "run_broadcast", "running", "pending", {}, False),
        ("linked-after-failed-attempt", "run_broadcast", "failed", "pending", {}, False),
        ("admitted-running", "run_broadcast", "running", "running", {}, True),
        ("previously-running", "run_broadcast", "pending", "running", {}, True),
        ("foreign-reference", "run_broadcast", "paused", "pending", {"foreign": True}, True),
        ("unrelated-kind", "quick_post", "paused", "pending", {}, True),
        ("legacy-direct", None, None, "pending", {}, True),
        ("network-unchanged", "network_broadcast", "pending", "pending", {}, True),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
async def test_startup_honors_linked_admission(monkeypatch, case, op_type, op_status, child_status, flags, expected):
    from services import broadcaster

    conn = await asyncpg.connect(DSN)
    transaction = conn.transaction()
    await transaction.start()
    try:
        bot_id = await conn.fetchval(
            "INSERT INTO managed_bots(token, bot_id, username, is_active, added_by) "
            "VALUES($1,$2,'startup_gate_fixture',TRUE,$3) RETURNING bot_id",
            f"{BOT}:synthetic-restart-fixture", BOT, OWNER)
        bid = await conn.fetchval(
            "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by, target_user_ids) "
            "VALUES($1,'synthetic selection only',1,$2,$3,'[71001]'::jsonb) RETURNING id",
            bot_id, child_status, OWNER)
        if op_type:
            params = ({"launched_bc_ids": [bid]} if op_type == "network_broadcast"
                      else {"broadcast_id": bid})
            await conn.execute(
                """INSERT INTO operation_queue(owner_id, op_type, status, params, label,
                       total_items, pause_requested, requires_approval, scheduled_for)
                   VALUES($1,$2,$3,$4::jsonb,'startup gate fixture',1,$5,$6,
                          CASE WHEN $7 THEN NOW() + interval '3 hours' ELSE NULL END)""",
                OWNER + int(flags.get("foreign", False)), op_type, op_status, json.dumps(params),
                flags.get("pause", False), flags.get("approval", False), flags.get("future", False))

        launch = Mock()
        monkeypatch.setattr(broadcaster, "start", launch)
        await broadcaster.resume_interrupted(conn)
        targets = [call.args for call in launch.call_args_list if call.args[2] == bid]
        assert bool(targets) is expected, case
        if expected:
            assert len(targets) == 1
            assert targets[0][7] == [71001]
        assert await conn.fetchval("SELECT status FROM broadcasts WHERE id=$1", bid) == (
            "cancelled" if case == "cancelled" else child_status)
        assert await conn.fetchval(
            "SELECT target_user_ids::text FROM broadcasts WHERE id=$1", bid) == "[71001]"
    finally:
        await transaction.rollback()
        await conn.close()


@pytest.mark.parametrize("missing_queue_guard", [False, True])
async def test_old_projection_does_not_drop_queue_policy(monkeypatch, missing_queue_guard):
    from database import db
    from services import broadcaster

    calls = []

    class OldProjection:
        async def execute(self, sql):
            assert "oq.status = 'cancelled'" in sql

        async def fetch(self, sql):
            calls.append(sql)
            for clause in (
                "oq.owner_id = b.created_by", "oq.scheduled_for > NOW()",
                "oq.pause_requested IS TRUE", "oq.requires_approval IS TRUE",
                "OR b.status = 'pending'",
            ):
                assert clause in sql
            if missing_queue_guard or len(calls) == 1:
                raise asyncpg.UndefinedColumnError("synthetic unavailable projection/guard")
            return []

    launch = Mock()
    monkeypatch.setattr(broadcaster, "start", launch)
    assert await db.get_interrupted_broadcasts(OldProjection()) == []
    calls.clear()
    await broadcaster.resume_interrupted(OldProjection())
    assert len(calls) == 2
    launch.assert_not_called()
