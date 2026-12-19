"""Exercise the real cancellation receipt SQL around an unconfirmed reply."""

from datetime import datetime, timezone
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import operation_bus


@pytest.mark.asyncio
@pytest.mark.parametrize("lose_ack", [False, True])
async def test_cancelled_queue_receipt_preserves_one_confirmed_row(
    monkeypatch, caplog, lose_ack,
):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires a disposable PostgreSQL connection")
    import asyncpg
    import services
    import sys

    read, announce = AsyncMock(return_value=(2, 1)), AsyncMock()
    worker = SimpleNamespace(_journal_counters=read, _announce_op_outcome=announce)
    monkeypatch.setitem(sys.modules, "services.op_worker", worker)
    monkeypatch.setattr(services, "op_worker", worker, raising=False)
    finish = datetime(2026, 12, 19, tzinfo=timezone.utc)
    conn = await asyncpg.connect(dsn)

    class Queue:
        updates = 0

        async def execute(self, sql, *params):
            self.updates += 1
            result = await conn.execute(sql, *params)
            if lose_ack and self.updates == 1:
                # PostgreSQL has finished the write. Retire the response
                # between the driver and the caller without external I/O.
                raise ConnectionError("private synthetic driver detail")
            return result

    try:
        await conn.execute("""
            CREATE TEMP TABLE operation_queue (
                id bigint PRIMARY KEY, owner_id bigint NOT NULL,
                status text NOT NULL, result jsonb,
                finished_at timestamptz, acct_wait_since timestamptz
            )
        """)
        await conn.execute(
            "INSERT INTO operation_queue VALUES (12,34,'cancelled',NULL,$1,$1)", finish,
        )
        queue = Queue()
        await operation_bus._close_cancelled_pending(
            queue, 12, 34, "fixture", {}, finished_at=finish,
        )
        assert queue.updates == 1
        row = await conn.fetchrow("SELECT result, acct_wait_since FROM operation_queue WHERE id=12")
        result = json.loads(row["result"])
        assert (result["status"], result["ok"], result["failed"]) == ("cancelled", 2, 1)
        assert row["acct_wait_since"] is None
        if lose_ack:
            announce.assert_not_awaited()
            assert "cancel_receipt_write_unconfirmed" in caplog.text
            assert "private synthetic driver detail" not in caplog.text
        else:
            announce.assert_awaited_once()

        # Explicit test re-entry, not a runtime retry. The receipt is already
        # present; even with different counters it cannot publish or overwrite.
        read.return_value = (99, 9)
        await operation_bus._close_cancelled_pending(
            queue, 12, 34, "fixture", {}, finished_at=finish,
        )
        assert await conn.fetchval("SELECT result FROM operation_queue WHERE id=12") == row["result"]
        assert announce.await_count == (0 if lose_ack else 1)
    finally:
        await conn.close()
