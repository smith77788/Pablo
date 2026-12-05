"""Hold the real project executor at its last boundary; never contact Telegram."""
import asyncio
import json
from time import perf_counter
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import account_manager, mini_app_operations, network_builder, op_worker
from services.mini_app_auth import make_token
from tests.test_restriction_cleanup_postgres import OWNER, _run, pytestmark

__all__ = ["pytestmark"]


@pytest.mark.parametrize("stop", ["cancel", "new-claim", "new-epoch", "pause", "allowed", "wire-cancel"])
def test_stale_project_attempt_never_reaches_transport(monkeypatch, stop):
    secret = "123456:synthetic-project-execution-stop"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setenv("INFRAGRAM_PROJECT_PILOT_IDS", str(OWNER))
    create = AsyncMock(return_value={"channel_id": 800000000 + (stop == "cancel")})
    monkeypatch.setattr(account_manager, "create_channel", create)
    promote = AsyncMock(return_value=True)
    monkeypatch.setattr(account_manager, "promote_to_admin", promote)
    monkeypatch.setattr(op_worker, "try_claim_account", AsyncMock(return_value=True))
    monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())
    monkeypatch.setattr(op_worker, "_governed_sleep", AsyncMock())
    monkeypatch.setattr(op_worker, "circuit_breaker_status", AsyncMock(return_value={}))
    monkeypatch.setattr(account_manager, "prime_account_transport", AsyncMock())

    async def scenario(pool, _):
        account = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
            OWNER,"project-boundary-"+stop)
        project = await pool.fetchval("INSERT INTO network_instances(owner_id,name) VALUES($1,'План') RETURNING id",
                                      OWNER)
        node = await pool.fetchval(
            "INSERT INTO network_nodes(instance_id,node_type,label) VALUES($1,'channel','Своя группа') RETURNING id",
            project)
        bound_ref = 900000001 if stop == "wire-cancel" else None
        if bound_ref is not None:
            await pool.execute("UPDATE network_nodes SET ref_id=$2,status='created' WHERE id=$1",node,bound_ref)
            staff = await pool.fetchval(
                """INSERT INTO network_nodes(instance_id,node_type,label,ref_id,status)
                   VALUES($1,'bot','Бот владельца',900000002,'created') RETURNING id""",project)
            await pool.execute(
                """INSERT INTO network_edges(instance_id,source_node_id,target_node_id,edge_type)
                   VALUES($1,$2,$3,'admin')""",project,staff,node)
        detail = await network_builder.get_instance_detail(pool, OWNER, project)
        params = {"instance_id": project, "account_id": account,
                  "topology_digest": network_builder.deployment_topology_digest(detail)}
        row = await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,claimed_by,started_at)
               VALUES($1,'deploy_network','running',$2::jsonb,$3,now()) RETURNING id,started_at""",
            OWNER,json.dumps(params),op_worker._WORKER_ID)
        op = row["id"]
        before_send, proceed = asyncio.Event(), asyncio.Event()

        async def hold_progress(*args):
            before_send.set()
            await proceed.wait()

        monkeypatch.setattr(op_worker, "_mark_progress", hold_progress)
        monkeypatch.setattr(op_worker, "_cancel_cache", {})
        dispatch = {"id": op, "owner_id": OWNER, "op_type": "deploy_network",
                    "params": params, "dispatch_claimed_at": row["started_at"]}
        if stop == "allowed":
            # Measure the actual row-lock admission on the same pool/fixture,
            # separate from network or queue latency.
            samples = []
            for _ in range(30):
                start = perf_counter()
                assert await op_worker._project_effect_gate(pool,op,OWNER,row["started_at"])
                samples.append((perf_counter()-start)*1000)
            print(f"project last-boundary guard p95={sorted(samples)[28]:.2f}ms (30 checks)")

        app = web.Application()
        mini_app_operations.setup_routes(app,pool)
        task = asyncio.create_task(op_worker._run_op_task(pool,None,dispatch))
        try:
            await asyncio.wait_for(before_send.wait(),4)
            if stop in ("cancel","wire-cancel"):
                async with TestClient(TestServer(app)) as client:
                    path = f"/api/miniapp/operation/{op}/cancel"
                    headers = {"Authorization": f"Bearer {make_token(OWNER + 1,secret)}"}
                    assert (await client.post(path,headers=headers)).status == 404
                    headers = {"Authorization": f"Bearer {make_token(OWNER,secret)}"}
                    assert (await client.post(path,headers=headers)).status == 200
            elif stop in ("new-claim","new-epoch"):
                next_worker = "new-worker" if stop == "new-claim" else op_worker._WORKER_ID
                await pool.execute("UPDATE operation_queue SET claimed_by=$2, started_at=now() WHERE id=$1",
                                   op,next_worker)
            elif stop == "pause":
                await pool.execute("UPDATE operation_queue SET pause_requested=true WHERE id=$1",op)
            proceed.set()
            await asyncio.wait_for(task,4)
            saved = await pool.fetchrow("SELECT status,ref_id FROM network_nodes WHERE id=$1",node)
            state = await pool.fetchrow("SELECT status,claimed_by,started_at FROM operation_queue WHERE id=$1",op)
            expected = {"cancel":"cancelled","wire-cancel":"cancelled","pause":"paused","allowed":"done"}
            assert state["status"] == expected.get(stop,"running")
            if stop == "allowed":
                create.assert_awaited_once()
                assert saved["ref_id"] == 800000000 and saved["status"] == "created"
            else:
                create.assert_not_awaited()
                assert saved["ref_id"] == bound_ref and saved["status"] != "creation_unconfirmed"
            promote.assert_not_awaited()
            if stop in ("new-claim","new-epoch"):
                assert state["claimed_by"] == next_worker and state["started_at"] > row["started_at"]
        finally:
            proceed.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=$1 AND acc_id=$2",OWNER,account)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2",account,OWNER)

    asyncio.run(_run(scenario))
