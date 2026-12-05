"""A late transport reply must not take over the next project's attempt."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from services import account_manager, network_builder, op_worker, operation_bus
from tests.test_restriction_cleanup_postgres import OWNER, _run, pytestmark

__all__ = ["pytestmark"]


@pytest.mark.parametrize("case", ["late-success", "late-loss", "closing-race", "cancelled", "current-loss"])
def test_project_late_transport_result_keeps_the_current_attempt(monkeypatch, case):
    monkeypatch.setenv("INFRAGRAM_PROJECT_PILOT_IDS", str(OWNER))
    monkeypatch.setattr(op_worker, "try_claim_account", AsyncMock(return_value=True))
    monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())
    monkeypatch.setattr(op_worker, "_governed_sleep", AsyncMock())
    monkeypatch.setattr(op_worker, "circuit_breaker_status", AsyncMock(return_value={}))
    monkeypatch.setattr(account_manager, "prime_account_transport", AsyncMock())
    monkeypatch.setattr(op_worker, "_cancel_cache", {})
    resource_id = 899000001
    lost = case in ("late-loss", "current-loss")
    replaced = case in ("late-success", "late-loss", "closing-race")
    reached, release = asyncio.Event(), asyncio.Event()

    async def transport(*args, **kwargs):
        reached.set()
        await release.wait()
        if lost:
            return {"error": "Нет ответа", "requires_reconciliation": True}
        return {"channel_id": resource_id, "type": "channel"}

    fake = AsyncMock(side_effect=transport)
    monkeypatch.setattr(account_manager, "create_channel", fake)

    async def scenario(pool, _):
        account = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
            OWNER,"project-late-result-"+case)
        project = await pool.fetchval(
            "INSERT INTO network_instances(owner_id,name) VALUES($1,'Проект') RETURNING id",OWNER)
        node = await pool.fetchval(
            "INSERT INTO network_nodes(instance_id,node_type,label) VALUES($1,'channel','Канал') RETURNING id",
            project)
        detail = await network_builder.get_instance_detail(pool,OWNER,project)
        params = {"instance_id":project,"account_id":account,
                  "topology_digest":network_builder.deployment_topology_digest(detail)}
        row = await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,claimed_by,started_at,total_items)
               VALUES($1,'deploy_network','running',$2::jsonb,$3,now(),1) RETURNING id,started_at""",
            OWNER,json.dumps(params),op_worker._WORKER_ID)
        op = row["id"]
        next_worker = op_worker._WORKER_ID if case == "closing-race" else "replacement-worker"

        async def replace():
            await pool.execute(
                """UPDATE operation_queue SET claimed_by=$2,started_at=clock_timestamp(),
                        result='{"attempt":"replacement"}'::jsonb,done_items=0
                   WHERE id=$1 AND owner_id=$3 AND status='running'""",op,next_worker,OWNER)

        if case == "closing-race":
            actual = op_worker._op_closed_by_us

            async def replace_inside_final_write(*args, **kwargs):
                await replace()
                return await actual(*args, **kwargs)

            monkeypatch.setattr(op_worker,"_op_closed_by_us",replace_inside_final_write)

        task = asyncio.create_task(op_worker._run_op_task(pool,None,{
            "id":op,"owner_id":OWNER,"op_type":"deploy_network","params":params,
            "dispatch_claimed_at":row["started_at"],
        }))
        try:
            await asyncio.wait_for(reached.wait(),4)
            assert await pool.fetchval("SELECT status FROM network_nodes WHERE id=$1",node) == "creation_unconfirmed"
            if case in ("late-success","late-loss"):
                await replace()
            elif case == "cancelled":
                assert await operation_bus.cancel(pool,op,OWNER)
            release.set()
            await asyncio.wait_for(task,5)
            state = await pool.fetchrow("SELECT status,claimed_by,started_at,result,done_items FROM operation_queue WHERE id=$1",op)
            marker = await pool.fetchrow("SELECT status,ref_id FROM network_nodes WHERE id=$1",node)
            fake.assert_awaited_once()
            if replaced:
                assert state["status"] == "running"
                assert state["claimed_by"] == next_worker and state["started_at"] > row["started_at"]
                assert json.loads(state["result"]) == {"attempt":"replacement"} and state["done_items"] == 0
            elif case == "cancelled":
                assert state["status"] == "cancelled"
            else:
                assert state["status"] == "failed" and "Требуется сверка" in state["result"]
            if lost:
                assert marker["ref_id"] is None and marker["status"] == "creation_unconfirmed"
            else:
                assert marker["ref_id"] == resource_id and marker["status"] == "created"
            if case == "late-loss":
                # Let the replacement actually run; an uncertain upstream
                # result is never a reason to send a second create request.
                monkeypatch.setattr(op_worker, "_WORKER_ID", next_worker)
                await op_worker._run_op_task(pool,None,{
                    "id":op,"owner_id":OWNER,"op_type":"deploy_network","params":params,
                    "dispatch_claimed_at":state["started_at"],
                })
                report = await pool.fetchrow("SELECT status,result FROM operation_queue WHERE id=$1",op)
                assert report["status"] == "failed" and "Требуется сверка" in report["result"]
                assert await pool.fetchval("SELECT status FROM network_nodes WHERE id=$1",node) == "creation_unconfirmed"
                fake.assert_awaited_once()
        finally:
            release.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=$1 AND acc_id=$2",OWNER,account)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2",account,OWNER)

    asyncio.run(_run(scenario))
