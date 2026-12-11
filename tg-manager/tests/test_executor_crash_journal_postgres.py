"""An executor exception is not a zero-target receipt if the journal is unreadable."""
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import asyncpg
import pytest

from services import op_worker
from tests.isolated_migrated_pg import migrated_local_dsn

__all__ = ["migrated_local_dsn"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["unknown", "pruned", "known-positive", "known-zero", "late-cancel", "late-winner", "successor"],
)
async def test_executor_crash_does_not_invent_target_counts(
    migrated_local_dsn, monkeypatch, case,
):
    owner = 78136210
    announce = AsyncMock()
    notify = AsyncMock()
    recurring = AsyncMock()
    handler = AsyncMock(side_effect=RuntimeError("synthetic executor stopped"))
    for name, replacement in {
        "circuit_breaker_status": AsyncMock(return_value={}),
        "_notify_operation_accepted": AsyncMock(),
        "_admit_claimed_dispatch": AsyncMock(return_value=True),
        "_maybe_requeue": AsyncMock(return_value=False),
        "_announce_op_outcome": announce,
        "_notify_operation_failed_attempt": notify,
        "_reschedule_recurring": recurring,
        "_audit": AsyncMock(),
        "_circuit_breaker_record": AsyncMock(),
        "release_operation_accounts": AsyncMock(),
        "handler_for": lambda kind: handler,
    }.items():
        monkeypatch.setattr(op_worker, name, replacement)
    reads = []
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as real:
        row = await real.fetchrow(
            """INSERT INTO operation_queue
                 (owner_id,op_type,status,params,claimed_by,started_at,done_items,total_items,max_retries)
               VALUES($1,'contacts_sync','running','{}',$2,now(),$3,3,0)
               RETURNING id,owner_id,op_type,params,started_at AS dispatch_claimed_at""",
            owner, op_worker._WORKER_ID, 0 if case == "known-zero" else 1,
        )
        if case != "known-zero":
            await real.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'synthetic-contact','ok')",
                row["id"],
            )

        if case == "pruned":
            await real.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", row["id"])

        class ReceiptConnection:
            def __init__(self, conn):
                self.conn = conn

            def __getattr__(self, name):
                return getattr(self.conn, name)

            async def fetchrow(self, sql, *args, **kwargs):
                if "count(*) FILTER (WHERE ok)" in sql and "operation_log" in sql:
                    reads.append(sql)
                    interleave = {
                        "late-cancel": "status='cancelled'",
                        "late-winner": "status='done',finished_at=now()",
                        "successor": "started_at=started_at+interval '1 second'",
                    }.get(case)
                    if interleave and len(reads) == 1:
                        await real.execute(
                            f"UPDATE operation_queue SET {interleave},"
                            "result=$2::jsonb WHERE id=$1", row["id"], json.dumps({"existing": case}),
                        )
                    if case == "unknown" or interleave:
                        raise ConnectionError("synthetic journal read outage")
                return await self.conn.fetchrow(sql, *args, **kwargs)

        class JournalBoundary:
            def __getattr__(self, name):
                return getattr(real, name)

            @asynccontextmanager
            async def acquire(self, *args, **kwargs):
                async with real.acquire(*args, **kwargs) as conn:
                    yield ReceiptConnection(conn)

        await op_worker._run_op_task(JournalBoundary(), None, dict(row))
        handler.assert_awaited_once()
        assert bool(reads) is (case != "pruned")
        state = await real.fetchrow(
            "SELECT status,result,done_items,finished_at FROM operation_queue WHERE id=$1",
            row["id"],
        )
        payload = json.loads(state["result"])
        protected = {"late-cancel": "cancelled", "late-winner": "done", "successor": "running"}
        if case in protected:
            assert state["status"] == protected[case]
            assert payload == {"existing": case}
            for observer in (announce, notify, recurring):
                observer.assert_not_awaited()
            return
        assert state["finished_at"] is not None
        if case in {"unknown", "pruned"}:
            assert state["status"] == "failed"
            assert state["done_items"] == 1
            assert payload.get("journal_unavailable") is True, payload
            assert not set(payload) & {"ok", "failed", "total"}
            assert announce.await_args.args[6:8] == (None, None)
            assert announce.await_args.kwargs["journal_unavailable"] is True
            assert "не подтверждены" in notify.await_args.args[-1]
        else:
            expected = 1 if case == "known-positive" else 0
            assert state["status"] == ("partial" if expected else "failed")
            assert (payload["ok"], payload["failed"]) == (expected, 0)
            assert "journal_unavailable" not in payload
            assert announce.await_args.args[6:8] == (expected, 0)
            assert announce.await_args.kwargs["journal_unavailable"] is False
        notify.assert_awaited_once()
        recurring.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("unavailable", [True, False])
async def test_outcome_event_distinguishes_outage_from_an_unrelated_missing_count(
    monkeypatch, unavailable,
):
    from services import compliance_engine, metrics
    from services.organism import spine

    emit = AsyncMock()
    audit = AsyncMock()
    measures = []
    monkeypatch.setattr(spine, "emit", emit)
    monkeypatch.setattr(compliance_engine, "record", audit)
    monkeypatch.setattr(metrics, "inc", lambda *args: measures.append(args))
    await op_worker._announce_op_outcome(
        None, 71, 78136210, "contacts_sync", {}, "failed", None, None,
        journal_unavailable=unavailable,
    )
    payload = emit.await_args.args[3]
    assert payload["status"] == "failed"
    if unavailable:
        assert payload["journal_unavailable"] is True
        assert not set(payload) & {"ok", "failed"}
    else:
        assert "journal_unavailable" not in payload
        assert (payload["ok"], payload["failed"]) == (None, None)
    assert measures == [("infragram_operations_total", {"op_type": "contacts_sync", "status": "failed"})]
    audit.assert_awaited_once()
