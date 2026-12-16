"""An old bot callback must not confirm a stale cancellation."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="INFRAGRAM_TEST_DSN required")


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["approval", "report"])
@pytest.mark.parametrize("outcome", ["race", "applied", "foreign"])
async def test_bot_cancel_ack_comes_from_the_owned_guarded_update(surface, outcome, monkeypatch):
    import asyncpg
    from bot.handlers import approval_flow, botmother_menu
    from services import operation_bus

    target = urlsplit(DSN)
    assert target.hostname in {"127.0.0.1", "::1", "localhost"} and target.port
    owner, other, op_id = 41, 42, 7
    starting = "waiting_approval" if surface == "approval" else "pending"
    advanced = "pending" if surface == "approval" else "done"
    actor = other if outcome == "foreign" else owner

    # Exercise actual operation_bus.cancel SQL; do not start a worker or send.
    stop_broadcast = AsyncMock()
    close_pending = AsyncMock()
    monkeypatch.setattr(operation_bus, "stop_linked_broadcasts", stop_broadcast)
    monkeypatch.setattr(operation_bus, "_close_cancelled_pending", close_pending)
    approval_toast = AsyncMock()
    edit = AsyncMock()
    monkeypatch.setattr(approval_flow, "safe_answer", approval_toast)
    monkeypatch.setattr(botmother_menu, "_edit", edit)

    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute("""
            CREATE TEMP TABLE operation_queue (
                id bigint PRIMARY KEY, owner_id bigint NOT NULL, status text NOT NULL,
                op_type text, params jsonb, finished_at timestamptz, result jsonb
            );
        """)
        await conn.execute("INSERT INTO operation_queue VALUES ($1,$2,$3,'fixture','{}',NULL,NULL)",
                           op_id, owner, starting)

        class Pool:
            async def fetchval(self, sql, *args):
                value = await conn.fetchval(sql, *args)
                if outcome == "race" and sql.startswith("SELECT owner_id"):
                    await self.advance()
                return value

            async def fetchrow(self, sql, *args):
                row = await conn.fetchrow(sql, *args)
                if outcome == "race" and sql.startswith("SELECT id, status"):
                    await self.advance()
                return row

            async def advance(self):
                # Deterministic interleaving: status read completes, then a competing
                # transaction's outcome is visible before the real cancellation SQL.
                await conn.execute(
                    "UPDATE operation_queue SET status=$1, result='{\"retained\":true}' WHERE id=$2",
                    advanced, op_id,
                )

        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=actor), answer=AsyncMock(),
            message=SimpleNamespace(edit_text=AsyncMock()),
        )
        handler = approval_flow.cb_approval_cancel if surface == "approval" else botmother_menu.cb_op_cancel
        await handler(callback, SimpleNamespace(op_id=op_id), Pool())
        row = await conn.fetchrow("SELECT status, finished_at, result FROM operation_queue WHERE id=$1", op_id)

        if outcome == "applied":
            assert row["status"] == "cancelled" and row["finished_at"] is not None
            stop_broadcast.assert_awaited_once()
            close_pending.assert_awaited_once()
            if surface == "approval":
                approval_toast.assert_awaited_once()
                assert "отменена" in callback.message.edit_text.await_args.args[0]
            else:
                assert "отменена" in callback.answer.await_args.args[0]
                assert "отменена" in edit.await_args.args[1]
            return

        assert row["status"] == (advanced if outcome == "race" else starting)
        assert row["finished_at"] is None
        if outcome == "race":
            assert '"retained": true' in row["result"]
        stop_broadcast.assert_not_awaited()
        close_pending.assert_not_awaited()
        callback.message.edit_text.assert_not_awaited()
        edit.assert_not_awaited()
        approval_toast.assert_not_awaited()
        callback.answer.assert_awaited_once()
        assert callback.answer.await_args.kwargs["show_alert"] is True
        assert "отменена" not in callback.answer.await_args.args[0]
    finally:
        await conn.close()
