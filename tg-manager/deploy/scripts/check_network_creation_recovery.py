"""Disposable PostgreSQL and signed Mini App HTTP; Telegram is simulated."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres

OWNER, OTHER, ACCOUNT = 71001, 71002, 31
RESOURCE = 9007199254740993
TOKEN = "1:synthetic-network-creation"


async def prepare(pool):
    for name in ("schema_v156.sql", "schema_v231_network_description.sql"):
        await pool.execute((ROOT / name).read_text())
    await pool.execute("""
       CREATE TABLE operation_queue(id bigint PRIMARY KEY,owner_id bigint,op_type text,
          status text, params jsonb, done_items integer);
       CREATE TABLE operation_audit(id bigserial PRIMARY KEY,owner_id bigint,action text,
          target text,result text,error_msg text,operation_id bigint,
          occurred_at timestamptz DEFAULT now());
       CREATE TABLE managed_channels(owner_id bigint,acc_id bigint,channel_id bigint,
          title text,username text,access_hash bigint,type text,is_creator boolean,
          tg_blocked_at timestamptz,tg_replaced_by bigint,added_at timestamptz DEFAULT now(),
          PRIMARY KEY(owner_id,channel_id));
       CREATE TABLE tg_accounts(id bigint,owner_id bigint,first_name text);
       CREATE TABLE managed_bots(bot_id bigint,added_by bigint,first_name text,deleted_at timestamptz);
       CREATE TABLE crosspost_links(owner_id bigint,source_channel_id bigint,target_channel_id bigint,
          account_id bigint,enabled boolean DEFAULT TRUE,
          PRIMARY KEY(owner_id,source_channel_id,target_channel_id));
    """)


async def scenario(dsn, baseline=False):
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import account_manager, brand_injection, mini_app_networks, network_builder, op_worker, resource_selector
    from services.mini_app_auth import make_token

    completed = []
    rejected_next = False
    restart_once = True

    async def telegram(*args, **kwargs):
        nonlocal restart_once, rejected_next
        if rejected_next:
            rejected_next = False
            return {"error": "Telegram отказал", "creation_refused": True}
        resource_id = RESOURCE + len(completed)
        completed.append(resource_id)
        if restart_once:
            restart_once = False
            # Telegram applied the write but the worker died before reading its answer.
            raise asyncio.CancelledError()
        return {"channel_id": resource_id, "type": "channel", "access_hash": 7}

    async with asyncpg.create_pool(dsn, min_size=2, max_size=10) as pool:
        await prepare(pool)
        project = await pool.fetchval("INSERT INTO network_instances(owner_id,name) VALUES($1,'Сеть') RETURNING id", OWNER)
        n1, n2 = [
            await pool.fetchval(
                "INSERT INTO network_nodes(instance_id,node_type,label) VALUES($1,'channel',$2) RETURNING id",
                project, name,
            ) for name in ("Главный канал", "Второй канал")
        ]
        app = web.Application()
        mini_app_networks.setup_routes(app, pool)
        url = f"/api/miniapp/networks/{project}"
        def headers(owner):
            return {"Authorization": "Bearer " + make_token(owner, TOKEN)}

        async def execute(op):
            return await op_worker._exec_deploy_network(pool, None, op, OWNER, {"instance_id": project})

        with (
            patch.object(account_manager, "create_channel", side_effect=telegram),
            patch.object(resource_selector, "select_account", AsyncMock(return_value={
                "id": ACCOUNT, "owner_id": OWNER, "session_str": "synthetic-local",
            })),
            patch.object(brand_injection, "is_user_free_tier", AsyncMock(return_value=False)),
            patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)),
            patch.object(op_worker, "_governed_sleep", AsyncMock()),
            patch.object(op_worker, "try_claim_account", AsyncMock(return_value=True)),
            patch.object(op_worker, "release_accounts", AsyncMock()),
        ):
            try:
                await execute(1)
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError("expected the simulated worker crash")
            assert len(completed) == 1
            async with TestClient(TestServer(app)) as client:
                async def get(path, owner=OWNER):
                    async with client.get(url + path, headers=headers(owner)) as r:
                        return r.status, await r.json()

                async def bind(rid, owner=OWNER):
                    async with client.post(url + "/reconcile_creation", headers=headers(owner),
                                           json={"node_id": n1, "resource_id": str(rid)}) as r:
                        return r.status, await r.json()

                status, plan = await get("/deploy_plan")
                assert status == 200
                if baseline:
                    assert plan["ready"] and plan["create"] == 2
                    await execute(2)
                    assert len(completed) == 3
                    print("BASELINE: same node created twice, 3 Telegram creations for 2 nodes")
                    return
                assert not plan["ready"] and plan["create"] == 1
                assert plan["blockers"][0]["node_id"] == n1
                assert "сверка" in (await execute(2))["summary"]
                assert len(completed) == 1
                assert (await network_builder.detach_node(pool, OWNER, n1))["status"] == 409
                assert (await get(f"/reconcile_creation?node_id={n1}", OTHER))[0] == 404
                assert (await bind(RESOURCE, OTHER))[0] == 404
                assert (await bind(RESOURCE))[0] == 404
                for uid, aid, rid, label, creator in (
                    (OWNER, ACCOUNT, RESOURCE, "Главный канал", True),
                    (OWNER, ACCOUNT+1, RESOURCE+11, "Чужой исполнитель", True),
                    (OWNER, ACCOUNT, RESOURCE+12, "Только админ", False),
                    (OTHER, ACCOUNT, RESOURCE+13, "Другой владелец", True),
                ):
                    await pool.execute(
                        """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,is_creator)
                           VALUES($1,$2,$3,$4,'channel',$5)""", uid, aid, rid, label, creator,
                    )
                assert (await bind(RESOURCE+11))[0] == 404
                assert (await bind(RESOURCE+12))[0] == 404
                assert (await bind(RESOURCE+13))[0] == 404
                status, choices = await get(f"/reconcile_creation?node_id={n1}&q=Главный")
                assert status == 200 and [x["id"] for x in choices["items"]] == [str(RESOURCE)], (status, choices)
                await pool.execute("""INSERT INTO operation_queue(id,owner_id,op_type,status,params)
                    VALUES(1,$1,'deploy_network','running',jsonb_build_object('instance_id',$2::integer))""", OWNER, project)
                for active in ("running", "scheduled", "waiting_approval"):
                    await pool.execute("UPDATE operation_queue SET status=$1 WHERE id=1", active)
                    assert (await bind(RESOURCE))[0] == 409
                await pool.execute("UPDATE operation_queue SET status='failed' WHERE id=1")
                for code, proof in await asyncio.gather(bind(RESOURCE), bind(RESOURCE)):
                    assert code == 200 and proof["resource_id"] == str(RESOURCE)
                assert await pool.fetchval(
                    "SELECT count(*) FROM operation_audit WHERE action='project_node_reconcile'"
                ) == 1
                detail = (await get(""))[1]
                assert detail["nodes"][0]["object_id_text"] == str(RESOURCE)
                assert "Создание ресурса сверено" in str(detail["topology_history"])
                fresh = (await get("/deploy_plan"))[1]
                assert fresh["ready"] and [step["node_id"] for step in fresh["steps"]] == [n2]
                rejected_next = True
                refused = await execute(3)
                assert refused["status"] == "failed" and len(completed) == 1
                assert (await get("/deploy_plan"))[1]["ready"], "definite rejection does not leave ambiguity"
                result = await execute(4)
                assert result["status"] == "done" and len(completed) == 2
                assert len({row["ref_id"] for row in (await network_builder.get_instance_detail(pool, OWNER, project))["nodes"]}) == 2
                await pool.execute(
                    "INSERT INTO network_edges(instance_id,source_node_id,target_node_id,edge_type) "
                    "VALUES($1,$2,$3,'crosspost')", project, n1, n2,
                )
                await pool.execute("ALTER TABLE crosspost_links RENAME TO fixture_unavailable_links")
                failed_write = await execute(5)
                assert failed_write["status"] == "failed" and failed_write["wired"] == 0
                await pool.execute("ALTER TABLE fixture_unavailable_links RENAME TO crosspost_links")
                assert (await execute(6))["wired"] == 1

                n3 = await pool.fetchval(
                    "INSERT INTO network_nodes(instance_id,node_type,label) VALUES($1,'channel','Резерв') RETURNING id", project)
                claims = await asyncio.gather(*(network_builder.reserve_network_creation(
                    pool, OWNER, project, n3, 100+i, ACCOUNT) for i in range(32)))
                assert sum(claims) == 1
                print("RECOVERY: 32 competing reservations → 1 winner, false link success suppressed")
                print("RECOVERY: verified crash → no repeat → one binding/audit → only missing node created")
    return


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--baseline", action="store_true")
    options = parser.parse_args()
    with postgres(options.pg_bin) as dsn:
        asyncio.run(scenario(dsn, options.baseline))
