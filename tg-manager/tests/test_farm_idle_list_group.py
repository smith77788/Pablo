"""Fold proven quiet Farm runs in the list, never delete rows or invent receipts."""
import json
import shutil
import subprocess

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401
from tests.miniapp_source import js_function


@pytest.mark.asyncio
async def test_farm_idle_marker_comes_from_exact_owned_receipt(migrated_local_dsn, monkeypatch):
    owner, token = 993301, "1:fixture-farm-list"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    zero = dict(status="done", ok=0, posts=0, bot_posts=0, joins=0, views=0, chat=0,
                checked=0, backup=0, post_fail=0, lost=0, notify_owner=False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        async def add(params=None, result=None, op="farm_tend", state="done", uid=owner, count=0):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,result,done_items)
                   VALUES($1,$2,$3,$4::jsonb,$5::jsonb,$6) RETURNING id""",
                uid, op, state, json.dumps({"scheduled": True} if params is None else params),
                json.dumps(zero if result is None else result), count,
            )

        quiet = await add()
        quiet_zero = await add(result={**zero, "tend_blockers": {"executor_unavailable": 0},
                                       "tend_issues": []})
        foreign = await add(uid=owner+1)
        normal = [
            await add(params={}),
            await add(params={"scheduled": "true"}),
            await add(params={"scheduled": True, "retry_of_op": 42}),
            await add(result={"posts": 0}),
            await add(result={**zero, "posts": False}),
            await add(result={**zero, "post_fail": 1}),
            await add(result={**zero, "checked": 1}),
            await add(result={**zero, "notify_owner": True}),
            await add(result={**zero, "tend_blockers": {"executor_unavailable": 1, "dup": 0}}),
            await add(result={**zero, "tend_blockers": [1]}),
            await add(result={**zero, "tend_issues": [{"title": "x", "reason": "некем публиковать"}]}),
            await add(),
            await add(op="farm_create"),
            await add(state="running"),
            await add(count=1),
            await add(),
        ]
        await pool.execute("UPDATE operation_queue SET dead_letter_receipt_due_at=now() WHERE id=$1",
                           normal[11])
        pruned = await add()
        await pool.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", pruned)
        normal.append(pruned)

        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status,message) "
            "VALUES($1,1,'synthetic','error','test')", normal[-2],
        )
        # A run that did its work cleanly folds too; the receipt above stays
        # reserved for runs that did nothing at all.
        busy = await add(result={**zero, "ok": 3, "posts": 2, "views": 1}, count=3)
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status,message) "
            "VALUES($1,1,'synthetic','ok','test')", busy,
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            # Прошлые проходы список по умолчанию прячет: смотрим по типу.
            resp = await client.get("/api/miniapp/operations?op_type=farm_tend,farm_create", headers={
                "Authorization": "Bearer " + make_token(owner, token),
            })
            assert resp.status == 200
            data = await resp.json()
            rows = {row["id"]: row for row in data["operations"]}
            assert foreign not in rows and data["total"] == len(normal) + 3
            assert rows[quiet]["farm_no_action_receipt"] is True
            assert rows[quiet_zero]["farm_no_action_receipt"] is True
            assert all(rows[i]["farm_no_action_receipt"] is False for i in normal + [busy])
            # The owner's screenshot: a screen of «Ферма: отлёжка — Завершена».
            # Clean scheduled runs fold whether or not they did anything; any
            # failure, loss, blocker, notice or unprovable journal keeps the row apart.
            clean = {normal[4], normal[6], normal[14]}
            assert all(rows[i]["farm_quiet_run"] is True for i in [quiet, quiet_zero, busy, *clean])
            assert all(rows[i]["farm_quiet_run"] is False for i in normal if i not in clean)
            assert all("result" not in r and "params" not in r for r in rows.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["journal_pruned", "dead_letter_receipt_due_at"])
async def test_farm_idle_marker_fails_closed_on_missing_schema(
    migrated_local_dsn, monkeypatch, missing,
):
    owner, token = 993302, "1:fixture-farm-legacy-list"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    zero = dict(status="done", ok=0, posts=0, bot_posts=0, joins=0, views=0, chat=0,
                checked=0, backup=0, post_fail=0, lost=0, notify_owner=False)
    conn = await asyncpg.connect(migrated_local_dsn)
    try:
        await conn.execute("CREATE TEMP TABLE operation_queue (LIKE operation_queue INCLUDING DEFAULTS)")
        # Only the two constant identifiers in the test matrix are accepted.
        assert missing in {"journal_pruned", "dead_letter_receipt_due_at"}
        await conn.execute(f"ALTER TABLE operation_queue DROP COLUMN {missing}")
        quiet = await conn.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,result,done_items)
               VALUES($1,'farm_tend','done','{"scheduled":true}'::jsonb,$2::jsonb,0) RETURNING id""",
            owner, json.dumps(zero),
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, conn)
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/miniapp/operations", headers={
                "Authorization": "Bearer " + make_token(owner, token),
            })
            assert resp.status == 200
            data = await resp.json()
            assert data["total"] == 1
            assert data["operations"][0]["id"] == quiet
            assert data["operations"][0]["farm_no_action_receipt"] is False
            assert data["operations"][0]["farm_quiet_run"] is False
    finally:
        await conn.close()


@pytest.mark.skipif(not shutil.which("node"), reason="нет node")
def test_farm_folding_keeps_details_and_normal_rows():
    script = js_function("renderOps") + r"""
const assert=require('node:assert/strict');
let h='', OPS_SEL_MODE=false;
const OPS_SEARCH_UNVERIFIED=false, OPS_SEL=new Set(), opRu=String;
const OPS_ROWS=[
 {id:1,op_type:'farm_tend',label:'One',status:'done',farm_quiet_run:true},
 {id:2,op_type:'farm_tend',label:'Manual',status:'done',farm_quiet_run:false},
 {id:3,op_type:'farm_tend',label:'Two',status:'done',farm_quiet_run:true},
 {id:4,op_type:'farm_tend',label:'Unknown',status:'done'},
 {id:5,op_type:'farm_tend',label:'Fault',status:'failed',farm_quiet_run:true},
];
let open=false;
const document={querySelector:()=>open?{}:null};
const txt=(id,v)=>{assert.equal(id,'opsList');h=v;}, num=String,esc=String,
  _opLifeBadge=()=>['test',''], _opFarmBadge=()=>null, _opFarmLine=()=>'', _opSnapshotTiming=()=>({wall:null}),
  opCanRetryTargets=()=>false,opCanRetry=()=>false,
  _renderOpsSelBar=()=>{},renderOpsLoadMore=()=>{};
renderOps();
assert.equal((h.match(/<details data-farm-run-group/g)||[]).length,1);
const split=h.split('</details>');
assert.match(split[0],/op-row-1/); assert.match(split[0],/op-row-3/);
assert.doesNotMatch(split[0],/op-row-2|op-row-4|op-row-5/);
assert.match(split[1],/op-row-2/); assert.match(split[1],/op-row-4/);
assert.match(split[1],/op-row-5/); assert.match(h,/openOpDetail\(3\)/);
assert.equal(OPS_ROWS.length,5);
open=true; renderOps(); assert.match(h,/<details data-farm-run-group open/);
OPS_SEL_MODE=true; renderOps();
assert.doesNotMatch(h,/<details/); assert.match(h,/toggleOpSel\(3\)/);
"""
    subprocess.run(["node", "-"], input=script, text=True, check=True)
