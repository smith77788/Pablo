"""Incomplete same-owner recovery evidence is not a durable zero."""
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
        if case in {"valid","foreign-children"}:
            sibling = await create(parent=root)
            await receipt(sibling, "synthetic-owned-sibling")
            assert await op_worker._journal_counters(pool, source, recovery_owner_id=owner) == (2,0)
        else:
            with pytest.raises(operation_bus.RetryChainUnreadable):
                await op_worker._journal_counters(pool, source, recovery_owner_id=owner)
