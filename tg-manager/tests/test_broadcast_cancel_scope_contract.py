"""No delivery; verify refusal and durable scope for owner cancellation."""
from unittest.mock import Mock

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [False, True])
async def test_live_task_stops_only_after_scoped_durable_return(monkeypatch, confirmed):
    from services import broadcaster, operation_bus

    cancelled = Mock()
    monkeypatch.setattr(broadcaster, "cancel", cancelled)

    class Store:
        async def fetch(self, query, *args):
            assert args == (11, 42)
            assert "oq.id=$1 AND oq.owner_id=$2 AND oq.status='cancelled'" in query
            assert "oq.owner_id = b.created_by" in query
            assert "b.status IN ('running','pending')" in query
            assert "RETURNING b.id" in query
            assert "oq.op_type = 'run_broadcast'" in query
            assert "oq.op_type = 'network_broadcast'" in query
            cancelled.assert_not_called()
            return [{"id": 21}] if confirmed else []

    result = await operation_bus.stop_linked_broadcasts(Store(), 11, 42)
    assert result == int(confirmed)
    if confirmed:
        cancelled.assert_called_once_with(21)
    else:
        cancelled.assert_not_called()


@pytest.mark.asyncio
async def test_legacy_read_does_not_drop_startup_cancellation_scope():
    from database import db

    calls = []

    class Store:
        async def execute(self, query):
            assert "oq.owner_id = b.created_by" in query
            assert "oq.status = 'cancelled'" in query

        async def fetch(self, query):
            assert "AND NOT EXISTS" in query
            assert "oq.owner_id = b.created_by" in query
            calls.append(query)
            if len(calls) == 1:
                raise asyncpg.UndefinedColumnError("fixture legacy optional column")
            return []

    assert await db.get_interrupted_broadcasts(Store()) == []
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_transient_write_never_uses_unconfirmed_worker_ids(monkeypatch):
    from services import broadcaster, op_worker, operation_bus

    calls, cancelled = [], Mock()
    monkeypatch.setattr(broadcaster, "cancel", cancelled)

    async def fast_sleep(_seconds):
        pass

    monkeypatch.setattr(operation_bus.asyncio, "sleep", fast_sleep)

    class OutageThenEmpty:
        async def fetch(self, query, *args):
            assert args == (55, 42)
            assert "oq.id=$1 AND oq.owner_id=$2 AND oq.status='cancelled'" in query
            calls.append(query)
            if len(calls) == 1:
                raise RuntimeError("synthetic database interruption")
            return []

    await op_worker._stop_broadcasts(OutageThenEmpty(), 55, 42)
    assert len(calls) == 2
    cancelled.assert_not_called()
