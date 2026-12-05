"""Use the same exact operation identifier for the detail and its journal."""
import os

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api

DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
async def test_detail_and_log_use_exact_operation_id_and_owner(monkeypatch):
    owner, other, op_id = 340011, 340012, 2147001007
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda req: owner if req.headers.get("X-Fixture")=="owner" else other)
    async with asyncpg.create_pool(DSN) as pool:
        try:
            await pool.execute(
                "INSERT INTO operation_queue(id,owner_id,op_type,status,params,label) "
                "VALUES($1,$2,'deploy_network','done','{}'::jsonb,'Example')", op_id, owner)
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status,message) "
                "VALUES($1,1,'Exact target','ok','Test only')", op_id)
            app=web.Application()
            mini_app_api.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                path=f"/api/miniapp/operation/{op_id}"
                detail=await client.get(path,headers={"X-Fixture":"owner"})
                assert detail.status==200
                assert (await detail.json())["operation_id"]==str(op_id)
                journal=await client.get(path+"/log",headers={"X-Fixture":"owner"})
                assert journal.status==200
                assert [r["target"] for r in (await journal.json())["logs"]]==["Exact target"]
                for suffix in ("","/log","/log.csv"):
                    assert (await client.get(path+suffix,headers={"X-Fixture":"other"})).status==404
        finally:
            await pool.execute("DELETE FROM operation_log WHERE op_id=$1",op_id)
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1 AND id=$2",owner,op_id)
