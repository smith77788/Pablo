"""Incomplete same-owner recovery evidence is not a durable zero."""
import asyncio
import json

import asyncpg
import pytest

from services import operation_bus, op_worker
from tests.isolated_migrated_pg import migrated_local_dsn

__all__ = ["migrated_local_dsn"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["valid", "missing", "foreign", "malformed", "cycle", "depth", "width", "foreign-children"],
)
async def test_recovery_counter_requires_a_bounded_owned_lineage(migrated_local_dsn, case):
    owner = 9716033
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        async def create(actor=owner, parent=None):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params)
                   VALUES($1,'check_accounts_health','failed',$2::jsonb) RETURNING id""",
                actor, json.dumps({} if parent is None else {"retry_of_op":parent}),
            )
        async def receipt(oid, target):
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,$2,'ok')",
                oid, target,
            )
        root = await create(owner if case != "foreign" else owner+1)
        source = await create(parent=str(root))
        await receipt(root, "synthetic-root")
        if case == "missing":
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", root)
        elif case == "malformed":
            await pool.execute("UPDATE operation_queue SET params=$2::jsonb WHERE id=$1",
                               source, json.dumps({"retry_of_op":f" {root}"}))
        elif case == "cycle":
            await pool.execute("UPDATE operation_queue SET params=$2::jsonb WHERE id=$1",
                               root, json.dumps({"retry_of_op":source}))
        elif case == "depth":
            for _ in range(operation_bus.RETRY_CHAIN_MAX+1):
                source = await create(parent=source)
        elif case in {"width","foreign-children"}:
            actor = owner if case == "width" else owner+1
            for n in range(operation_bus.RETRY_FAMILY_MAX+1):
                child = await create(actor,parent=root)
                await receipt(child, f"synthetic-child-{n}")
                if case == "foreign-children":
                    await pool.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", child)
        if case in {"valid","foreign-children"}:
            sibling = await create(parent=root)
            await receipt(sibling, "synthetic-owned-sibling")
            assert await op_worker._journal_counters(pool, source, recovery_owner_id=owner) == (2,0)
        else:
            with pytest.raises(operation_bus.RetryChainUnreadable):
                await op_worker._journal_counters(pool, source, recovery_owner_id=owner)


@pytest.mark.asyncio
async def test_recovery_counter_uses_one_receipt_snapshot(migrated_local_dsn, monkeypatch):
    owner = 9716034
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        async def create(params):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params)
                   VALUES($1,'check_accounts_health','failed',$2::jsonb) RETURNING id""",
                owner, json.dumps(params),
            )

        old_parent = await create({})
        new_parent = await create({})
        source = await create({"retry_of_op": old_parent})

        async def receipt(db, op_id, step, target):
            await db.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,$2,$3,'ok')",
                op_id, step, target,
            )

        await receipt(pool, old_parent, 1, "old")
        await receipt(pool, new_parent, 1, "new")
        await receipt(pool, new_parent, 2, "new-extra")

        lineage = operation_bus.owned_recovery_journal_family

        async def change_after_lineage(db, *args):
            ids = await lineage(db, *args)
            assert set(ids) == {old_parent, source}
            async with pool.acquire() as writer, writer.transaction():
                await writer.execute(
                    "UPDATE operation_queue SET params=$2::jsonb WHERE id=$1",
                    source, json.dumps({"retry_of_op": new_parent}),
                )
                await receipt(writer, source, 1, "source-after-move")
            return ids

        with monkeypatch.context() as patch:
            patch.setattr(operation_bus, "owned_recovery_journal_family", change_after_lineage)
            assert await op_worker._journal_counters(pool, source, recovery_owner_id=owner) == (1, 0)
        assert await op_worker._journal_counters(pool, source, recovery_owner_id=owner) == (3, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [False, True])
async def test_owned_count_retries_the_whole_read_only_snapshot(migrated_local_dsn, monkeypatch, persistent):
    owner = 9716035
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=1) as pool:
        source = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params)
               VALUES($1,'check_accounts_health','failed','{}') RETURNING id""",
            owner,
        )
        lineage = operation_bus.owned_recovery_journal_family
        calls = 0

        async def fail_transaction(conn, *args):
            nonlocal calls
            calls += 1
            assert await conn.fetchval("SHOW transaction_read_only") == "on"
            assert await conn.fetchval("SHOW transaction_isolation") == "repeatable read"
            if calls == 1 or persistent:
                await conn.fetchval("SELECT 1 / 0")
            return await lineage(conn, *args)

        monkeypatch.setattr(operation_bus, "owned_recovery_journal_family", fail_transaction)
        monkeypatch.setattr(op_worker, "_JOURNAL_READ_RETRY_DELAY_S", 0)
        if persistent:
            with pytest.raises(asyncpg.DivisionByZeroError):
                await op_worker._journal_counters(pool, source, recovery_owner_id=owner)
        else:
            assert await op_worker._journal_counters(pool, source, recovery_owner_id=owner) == (0, 0)
        assert calls == 2
        assert await pool.fetchval("SHOW transaction_read_only") == "off"


@pytest.mark.asyncio
async def test_cancelled_recovery_read_releases_its_snapshot(migrated_local_dsn, monkeypatch):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=1) as pool:
        entered = asyncio.Event()

        async def stall(conn, *args):
            assert await conn.fetchval("SHOW transaction_read_only") == "on"
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(operation_bus, "owned_recovery_journal_family", stall)
        task = asyncio.create_task(op_worker._journal_counters(pool, 12, recovery_owner_id=9716036))
        try:
            await asyncio.wait_for(entered.wait(), 2)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert await asyncio.wait_for(pool.fetchval("SHOW transaction_read_only"), 2) == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("member", ["source", "ancestor", "descendant"])
@pytest.mark.parametrize("retained_receipt", [False, True])
async def test_recovery_count_does_not_certify_pruned_receipts(
    migrated_local_dsn, member, retained_receipt,
):
    owner = 9717001
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        async def create(parent=None):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,finished_at)
                   VALUES($1,'check_accounts_health','failed',$2::jsonb,now()-interval '40 days')
                   RETURNING id""",
                owner, json.dumps({} if parent is None else {"retry_of_op": parent}),
            )

        root = await create()
        source = await create(root)
        child = await create(source)
        retired = {"source": source, "ancestor": root, "descendant": child}[member]
        assert await op_worker._journal_counters(pool, source, recovery_owner_id=owner) == (0, 0)
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'synthetic-receipt','ok')",
            retired,
        )
        assert await op_worker._journal_counters(pool, source, recovery_owner_id=owner) == (1, 0)
        if retained_receipt:
            # The maintenance flag is set before deletion; even the presence
            # of a surviving entry is not evidence that the whole log remains.
            await pool.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", retired)
        else:
            from services.db_maintenance import _prune_operation_log
            deleted, err = await _prune_operation_log(pool)
            assert err is None and deleted == 1
        assert await pool.fetchval("SELECT journal_pruned FROM operation_queue WHERE id=$1", retired)
        assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", retired) == int(retained_receipt)
        with pytest.raises(operation_bus.RetryChainUnreadable):
            await op_worker._journal_counters(pool, source, recovery_owner_id=owner)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_params", [None, [], "not-a-params-object"])
async def test_non_object_parameters_are_not_a_proven_lineage_root(migrated_local_dsn, bad_params):
    owner = 9717002
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        async def create(params):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params)
                   VALUES($1,'check_accounts_health','failed',$2::jsonb) RETURNING id""",
                owner, json.dumps(params),
            )

        root = await create(bad_params)
        source = await create({"retry_of_op": root})
        for subject in (root, source):
            with pytest.raises(operation_bus.RetryChainUnreadable):
                await op_worker._journal_counters(pool, subject, recovery_owner_id=owner)
