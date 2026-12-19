"""A terminal report must distinguish a confirmed zero from unknown evidence."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER = 9718491


async def _operation(pool, *, owner=OWNER, parent=None, status="failed", pruned=False, total=5):
    params = {"retry_of_op": parent} if parent is not None else {}
    return await pool.fetchval(
        """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,
                                        journal_pruned,started_at,finished_at)
           VALUES($1,'check_owned_restrictions',$2,$3::jsonb,$4,1,$5,
                  now()-interval '40 minutes',now()-interval '30 minutes')
           RETURNING id""", owner, status, json.dumps(params), total, pruned,
    )


async def _receipt(pool, oid, target, status="ok"):
    await pool.execute(
        "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,$2,$3)",
        oid, target, status,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("gap", ["pruned_root", "pruned_parent", "missing_parent",
                                  "foreign_parent", "cycle", "overwide", "overdeep",
                                  "array_root", "scalar_root", "null_root", "array_parent"])
async def test_abandoned_cancellation_never_persists_an_unproven_count(monkeypatch, migrated_local_dsn, gap):
    from services import op_worker

    announce = AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(op_worker, "sharded_mode", lambda: False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        parent = None
        if gap == "pruned_parent":
            parent = await _operation(pool, pruned=True)
        elif gap == "array_parent":
            parent = await _operation(pool)
            await _receipt(pool, parent, "synthetic-ancestor")
        elif gap == "missing_parent":
            parent = 2147483647
        elif gap == "foreign_parent":
            parent = await _operation(pool, owner=OWNER + 1)
            await _receipt(pool, parent, "synthetic-foreign")
        elif gap == "overdeep":
            for _ in range(11):
                parent = await _operation(pool, parent=parent)
        oid = await _operation(pool, parent=parent, status="cancelled", pruned=gap=="pruned_root")
        if gap in {"array_root", "scalar_root", "null_root", "array_parent"}:
            invalid = {"array_root": "[]", "scalar_root": "123", "null_root": "null", "array_parent": "[]"}
            await pool.execute("UPDATE operation_queue SET params=$2::jsonb WHERE id=$1",
                               parent if gap == "array_parent" else oid, invalid[gap])
        if gap == "cycle":
            await pool.execute(
                "UPDATE operation_queue SET params=jsonb_build_object('retry_of_op',id) WHERE id=$1",
                oid,
            )
        if gap == "overwide":
            for _ in range(50):
                await _operation(pool, parent=oid)
        if gap != "pruned_root":
            await _receipt(pool, oid, "synthetic-local")

        assert await op_worker._watchdog_cancelled_orphans(pool) == 0
        row = await pool.fetchrow("SELECT status,result,done_items FROM operation_queue WHERE id=$1", oid)
        assert tuple(row) == ("cancelled", None, 1)
        assert await pool.fetchval(
            "SELECT count(*) FROM operation_log WHERE op_id=$1", oid,
        ) == (0 if gap == "pruned_root" else 1)
        announce.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_history", [True,False])
async def test_same_owner_complete_history_preserves_real_counts(monkeypatch, migrated_local_dsn, with_history):
    from services import op_worker

    monkeypatch.setattr(op_worker, "_announce_op_outcome", AsyncMock())
    monkeypatch.setattr(op_worker, "sharded_mode", lambda: False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        parent = await _operation(pool) if with_history else None
        oid = await _operation(pool, parent=parent, status="cancelled")
        if parent:
            sibling = await _operation(pool, parent=parent)
            foreign = await _operation(pool, owner=OWNER+1, parent=parent)
            await _receipt(pool,parent,"retry-target","error")
            await _receipt(pool,oid,"retry-target")
            await _receipt(pool,sibling,"sibling-target")
            await _receipt(pool,sibling,"failed-target","error")
            await _receipt(pool,foreign,"synthetic-foreign")
        else:
            await pool.execute("UPDATE operation_queue SET done_items=0 WHERE id=$1", oid)
        assert await op_worker._watchdog_cancelled_orphans(pool) == 1
        raw = await pool.fetchval("SELECT result FROM operation_queue WHERE id=$1", oid)
        result = json.loads(raw)
        assert (result["ok"],result["failed"]) == ((2,1) if parent else (0,0))
        assert await op_worker._watchdog_cancelled_orphans(pool) == 0


@pytest.mark.asyncio
async def test_irrecoverable_old_rows_do_not_starve_later_confirmed_result(monkeypatch, migrated_local_dsn):
    from services import op_worker

    monkeypatch.setattr(op_worker, "_announce_op_outcome", AsyncMock())
    monkeypatch.setattr(op_worker, "sharded_mode", lambda: False)
    monkeypatch.setattr(op_worker, "_CANCEL_ORPHAN_BATCH", 2)
    scan = op_worker._CancelOrphanScan()
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        old = [await _operation(pool, pruned=True, status="cancelled") for _ in range(2)]
        later = await _operation(pool, status="cancelled")
        await _receipt(pool, later, "synthetic-result")
        assert await op_worker._watchdog_cancelled_orphans(pool, scan=scan) == 0
        assert scan.after_id == old[-1]
        assert await op_worker._watchdog_cancelled_orphans(pool, scan=scan) == 1
        assert scan.after_id == 0
        rows = await pool.fetch(
            "SELECT id,result FROM operation_queue WHERE id=ANY($1) ORDER BY id", [*old, later],
        )
        assert [row["result"] is None for row in rows] == [True, True, False]
        assert json.loads(rows[-1]["result"])["ok"] == 1


@pytest.mark.asyncio
async def test_cancel_from_queue_stops_but_does_not_publish_an_unproven_result(monkeypatch, migrated_local_dsn):
    from services import op_worker, operation_bus

    announce = AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        parent = await _operation(pool, pruned=True)
        oid = await _operation(pool, parent=parent, status="pending")
        await _receipt(pool, oid, "synthetic-receipt")
        assert await operation_bus.cancel(pool, oid, OWNER)
        row = await pool.fetchrow("SELECT status,result FROM operation_queue WHERE id=$1", oid)
        assert tuple(row) == ("cancelled",None)
        announce.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["ancestry", "pruned"])
@pytest.mark.parametrize("sharded", [False, True])
async def test_orphan_receipt_refuses_changed_source_after_snapshot(monkeypatch, migrated_local_dsn, change, sharded):
    from services import op_worker

    announce = AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(op_worker, "sharded_mode", lambda: sharded)
    counters = op_worker._journal_counters
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        old = await _operation(pool)
        new = await _operation(pool)
        oid = await _operation(pool, parent=old, status="cancelled")
        await _receipt(pool, old, "synthetic-old")
        await _receipt(pool, new, "synthetic-new")
        await _receipt(pool, oid, "synthetic-direct")
        # Only mutate the source after the real read-only PostgreSQL snapshot
        # is complete and before the real result UPDATE acquires the row.
        changed = False

        async def read_then_change(chosen_pool, chosen_id, **kwargs):
            nonlocal changed
            result = await counters(chosen_pool, chosen_id, **kwargs)
            if chosen_id == oid and not changed:
                changed = True
                if change == "ancestry":
                    await pool.execute(
                        "UPDATE operation_queue SET params=jsonb_build_object('retry_of_op',$2::bigint) WHERE id=$1",
                        oid, new,
                    )
                    await _receipt(pool, new, "synthetic-new-second")
                else:
                    await pool.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", oid)
            return result

        monkeypatch.setattr(op_worker, "_journal_counters", read_then_change)
        assert await op_worker._watchdog_cancelled_orphans(pool) == 0
        assert changed
        row = await pool.fetchrow("SELECT status,result FROM operation_queue WHERE id=$1", oid)
        assert tuple(row) == ("cancelled", None)
        announce.assert_not_awaited()
        if change == "pruned":
            assert await op_worker._watchdog_cancelled_orphans(pool) == 0
        else:
            assert await op_worker._watchdog_cancelled_orphans(pool) == 1
            result = json.loads(await pool.fetchval("SELECT result FROM operation_queue WHERE id=$1", oid))
            assert (result["ok"], result["failed"]) == (3, 0)
            assert await op_worker._watchdog_cancelled_orphans(pool) == 0
            announce.assert_awaited_once()
