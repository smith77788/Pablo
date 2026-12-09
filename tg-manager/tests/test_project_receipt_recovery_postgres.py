"""Keep a real transport acknowledgement when the local catalogue write fails."""
import asyncio
import json
from time import perf_counter
from unittest.mock import AsyncMock

import pytest

from services import account_manager, network_builder, op_worker, operation_bus
from tests.test_restriction_cleanup_postgres import OWNER, _run, pytestmark

__all__ = ["pytestmark"]


@pytest.mark.parametrize("outcome", ["recover", "cancel", "persistent-failure", "remaining-steps", "earlier-success", "renamed", "catalog-already-synced", "late-pause", "late-approval", "late-schedule"])
def test_project_repairs_a_confirmed_receipt_without_repeating_transport(monkeypatch, outcome):
    monkeypatch.setenv("INFRAGRAM_PROJECT_PILOT_IDS", str(OWNER))
    monkeypatch.setattr(op_worker,"try_claim_account",AsyncMock(return_value=True))
    monkeypatch.setattr(op_worker,"release_accounts",AsyncMock())
    monkeypatch.setattr(op_worker,"_governed_sleep",AsyncMock())
    monkeypatch.setattr(op_worker,"circuit_breaker_status",AsyncMock(return_value={}))
    monkeypatch.setattr(op_worker,"_cancel_cache",{})
    monkeypatch.setattr(op_worker,"_shutting_down",False)
    monkeypatch.setenv("OP_SHARDED_EXECUTOR","0")
    monkeypatch.setattr(account_manager,"prime_account_transport",AsyncMock())
    result={"channel_id":89844001,"type":"channel","access_hash":1247}
    create = AsyncMock(return_value=result)
    if outcome=="earlier-success":
        create.side_effect=[{**result,"channel_id":89844002},result]
    expected_calls=2 if outcome=="earlier-success" else 1
    monkeypatch.setattr(account_manager,"create_channel",create)

    async def scenario(pool,_):
        owner=OWNER
        account=await pool.fetchval("INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
                                    owner,"receipt-fixture-"+outcome)
        project=await pool.fetchval("INSERT INTO network_instances(owner_id,name) VALUES($1,'Проект') RETURNING id",owner)
        if outcome=="earlier-success":
            await pool.execute("INSERT INTO network_nodes(instance_id,node_type,label,created_at) "
                               "VALUES($1,'channel','Первый канал',now()-interval '1 hour')",project)
        node=await pool.fetchval("INSERT INTO network_nodes(instance_id,node_type,label) VALUES($1,'channel','Канал') RETURNING id",project)
        if outcome=="remaining-steps":
            await pool.execute("INSERT INTO network_nodes(instance_id,node_type,label) VALUES($1,'channel','Второй канал')",project)
        topo=await network_builder.get_instance_detail(pool,owner,project)
        params={"instance_id":project,"account_id":account,
                "topology_digest":network_builder.deployment_topology_digest(topo)}
        op, stamp=await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,claimed_by,started_at,total_items)
               VALUES($1,'deploy_network','running',$2::jsonb,$3,now(),$4) RETURNING id,started_at""",
            owner,json.dumps(params),op_worker._WORKER_ID,len(topo["nodes"]))
        dispatch={"id":op,"owner_id":owner,"op_type":"deploy_network","params":params,"dispatch_claimed_at":stamp}
        try:
            await pool.execute("""
                CREATE OR REPLACE FUNCTION fixture_project_catalog_error() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN
                    IF NEW.channel_id=89844001 AND NEW.owner_id=992658 THEN
                        RAISE EXCEPTION 'fixture: catalogue not writable';
                    END IF;
                    RETURN NEW;
                END $$;
                CREATE TRIGGER project_failing_catalog BEFORE INSERT OR UPDATE ON managed_channels
                FOR EACH ROW EXECUTE FUNCTION fixture_project_catalog_error();
            """)
            late = {
                "late-pause": ("pause_requested=TRUE", "paused"),
                "late-approval": ("requires_approval=TRUE", "waiting_approval"),
                "late-schedule": ("scheduled_for=now()+interval '1 hour'", "pending"),
            }.get(outcome)
            if late:
                real_record = op_worker._record_network_node

                async def record_and_signal(*args, **kwargs):
                    accepted = await real_record(*args, **kwargs)
                    if not accepted:
                        await pool.execute(
                            f"UPDATE operation_queue SET {late[0]} WHERE id=$1 AND owner_id=$2",
                            op, owner,
                        )
                    return accepted

                monkeypatch.setattr(op_worker, "_record_network_node", record_and_signal)
            await op_worker._run_op_task(pool,None,dispatch)
            state = await pool.fetchrow(
                """SELECT status, scheduled_for>now() AS scheduled,
                          scheduled_for>now()+interval '55 minutes' AS not_shortened,
                          started_at, claimed_by
                   FROM operation_queue WHERE id=$1""", op,
            )
            assert state["started_at"] is None and state["claimed_by"] is None
            if late:
                assert state["status"] == late[1]
                if outcome == "late-schedule":
                    assert state["not_shortened"]
            else:
                assert state["status"] == "pending" and state["scheduled"]
            assert await pool.fetchval("SELECT ref_id FROM network_nodes WHERE id=$1",node) is None
            assert await pool.fetchval("SELECT target_id FROM project_create_receipts WHERE node_id=$1",node)==89844001
            assert create.await_count==expected_calls
            if late:
                await pool.execute(
                    "UPDATE operation_queue SET pause_requested=FALSE,requires_approval=FALSE "
                    "WHERE id=$1 AND owner_id=$2", op, owner,
                )
            if outcome=="cancel":
                assert await operation_bus.cancel(pool,op,owner)
                await op_worker._run_op_task(pool,None,dispatch)
                assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1",op)=="cancelled"
                assert await pool.fetchval("SELECT ref_id FROM network_nodes WHERE id=$1",node) is None
                return
            if outcome!="persistent-failure":
                await pool.execute("DROP TRIGGER project_failing_catalog ON managed_channels")
            if outcome=="renamed":
                await pool.execute("UPDATE network_nodes SET label='Переименован' WHERE id=$1",node)
            if outcome=="catalog-already-synced":
                await pool.execute(
                    """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,access_hash,type)
                       VALUES($1,$2,89844001,'Новое название из сверки',9374,'channel')""",owner,account)
            # A new attempt/worker after the technical delay, with the
            # original signed plan and original operation, no new launch.
            monkeypatch.setattr(op_worker,"_WORKER_ID","new-fixture-executor")
            if outcome=="recover":
                async with pool.acquire() as conn,conn.transaction():
                    assert await op_worker._restore_project_create_receipt(conn,owner+1,project,op,account) is None
                    assert await op_worker._restore_project_create_receipt(conn,owner,project,op,account+1) is None
                    assert await op_worker._restore_project_create_receipt(conn,owner,project,op+1,account) is None
                delay=await pool.fetchval(
                    "SELECT EXTRACT(EPOCH FROM (scheduled_for-now())) FROM operation_queue WHERE id=$1",op)
                await asyncio.sleep(max(float(delay),0)+.05)
                await pool.execute("DELETE FROM executor_lease")
                assert await op_worker._rguard.acquire_executor_lease(pool,op_worker._WORKER_ID)
                # Postgres CI shards share their fixture database across test files.
                # Dispatch only this operation, not stale jobs from another fixture
                # that use the same patched transport and inflate its call count.
                # Exercise the real queue claim and preserve the no-repeat assertion.
                await pool.execute(
                    """UPDATE operation_queue
                       SET created_at=LEAST(now(), (SELECT MIN(created_at) FROM operation_queue))
                                      -interval '1 second'
                       WHERE id=$1 AND owner_id=$2""",
                    op, owner,
                )
                start=perf_counter()
                await op_worker._process_pending(pool,None,slot_cap=1)
                for _ in range(60):
                    if await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1",op)=="done":
                        break
                    await asyncio.sleep(.05)
            else:
                resumed=await pool.fetchval(
                    """UPDATE operation_queue SET status='running',scheduled_for=NULL,
                           claimed_by=$2,started_at=now() WHERE id=$1 RETURNING started_at""",
                    op,op_worker._WORKER_ID)
                start=perf_counter()
                await op_worker._run_op_task(pool,None,{**dispatch,"dispatch_claimed_at":resumed})
            print(f"local recovery outcome={outcome}: {(perf_counter()-start)*1000:.1f}ms")
            assert create.await_count==expected_calls
            state=await pool.fetchrow("SELECT status,result,done_items FROM operation_queue WHERE id=$1",op)
            if outcome in ("persistent-failure","renamed"):
                assert state["status"]=="failed"
                assert await pool.fetchval("SELECT target_id FROM project_create_receipts WHERE node_id=$1",node)==89844001
            else:
                assert state["status"]==("partial" if outcome=="remaining-steps" else "done")
                assert await pool.fetchval("SELECT ref_id FROM network_nodes WHERE id=$1",node)==89844001
                catalog=await pool.fetchrow("SELECT title,access_hash FROM managed_channels WHERE owner_id=$1 AND channel_id=89844001",owner)
                assert catalog["access_hash"]==(9374 if outcome=="catalog-already-synced" else 1247)
                if outcome=="catalog-already-synced":
                    assert catalog["title"]=="Новое название из сверки"
                assert await pool.fetchval("SELECT target_id FROM project_create_receipts WHERE node_id=$1",node) is None
                if outcome=="earlier-success":
                    assert state["done_items"]==2
                    assert await pool.fetchval(
                        "SELECT count(*) FROM network_nodes WHERE instance_id=$1 AND ref_id IS NOT NULL",project)==2
        finally:
            await pool.execute("DROP TRIGGER IF EXISTS project_failing_catalog ON managed_channels")
            await pool.execute("DROP FUNCTION IF EXISTS fixture_project_catalog_error()")
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=$1 AND acc_id=$2",owner,account)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2",account,owner)

    asyncio.run(_run(scenario))
