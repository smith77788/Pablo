"""Confirmed-receipt retry, real disposable PostgreSQL, no external calls."""
import ast
import asyncio
import json
import math
import os
from pathlib import Path
from statistics import median
import time
from urllib.parse import urlsplit

import asyncpg
import pytest

OWNER, OUTSIDER = 95347211, 95347212
TARGET = 81500777001


class Meter:
    def __init__(self, conn, rtt):
        self.conn, self.rtt = conn, rtt
        self.calls = 0

    async def _call(self, fn, *args, **kwargs):
        self.calls += 1
        if self.rtt:
            await asyncio.sleep(self.rtt)
        return await fn(*args, **kwargs)

    async def fetchrow(self, *args, **kwargs):
        return await self._call(self.conn.fetchrow, *args, **kwargs)

    async def execute(self, *args, **kwargs):
        return await self._call(self.conn.execute, *args, **kwargs)


def baseline_fn(worker, env="INFRAGRAM_RECEIPT_BASELINE", name="_restore_project_create_receipt"):
    path = os.getenv(env)
    if not path:
        return None
    source = Path(path).read_text()
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.AsyncFunctionDef)
                and n.name == name)
    module = dict(vars(worker))
    exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), module)
    return module[node.name]


def summarize(values):
    return round(median(values), 2), round(sorted(values)[math.ceil(.95*len(values))-1], 2)


@pytest.mark.asyncio
async def test_confirmed_receipt_retry_owned_persistence(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires local disposable PostgreSQL")
    if urlsplit(dsn).hostname not in {"127.0.0.1", "::1", "localhost"}:
        pytest.fail("disposable loopback only")
    from database import db
    from services import account_manager, network_builder, op_worker as w

    async def no_dm(*args, **kwargs):
        return False

    def forbidden(*args, **kwargs):
        pytest.fail("confirmed local recovery must not reach Telegram")

    monkeypatch.setenv("INFRAGRAM_PROJECT_PILOT_IDS", str(OWNER))
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(db,"notify_if_enabled",no_dm)
    monkeypatch.setattr(account_manager,"create_channel",forbidden)
    monkeypatch.setattr(account_manager,"create_forum_supergroup",forbidden)
    monkeypatch.setattr(account_manager,"_make_client",forbidden)
    old = baseline_fn(w)
    new = w._restore_project_create_receipt
    current_worker = w._run_op_task
    previous_worker = baseline_fn(w, "INFRAGRAM_RECEIPT_FINISH_BASELINE", "_run_op_task")
    previous_progress_worker = baseline_fn(w, "INFRAGRAM_RECEIPT_PROGRESS_BASELINE", "_run_op_task")
    current_dispatch = w.handler_for
    # Свой исполнитель и своя очередь: тест зовёт _process_pending(slot_cap=1),
    # а тот берёт самую старую pending-операцию в общей базе части CI и не
    # стартует вовсе, если процесс помечен «останавливается» или слот занят
    # операцией из соседнего файла. Так было, когда раскладка частей поставила
    # этот файл после других тестов исполнителя.
    monkeypatch.setattr(w, "_shutting_down", False)
    monkeypatch.setattr(w, "_active_op_ids", set())
    monkeypatch.setattr(w, "_active_op_tasks", set())
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        w.init_op_worker_pool(pool)
        await pool.execute("UPDATE operation_queue SET status='paused' WHERE status='pending'")
        aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status)
            VALUES($1,'fixture-receipt-bench','not-a-session',true,'active') RETURNING id
        """, OWNER)
        far_aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status)
            VALUES($1,'fixture-receipt-foreign','not-a-session',true,'active') RETURNING id
        """, OUTSIDER)
        await pool.execute("""
            INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,access_hash,type)
            VALUES($1,$2,$3,'foreign synchronous card',8,'channel')
        """, OUTSIDER, far_aid, TARGET)
        pending_ids = []
        project_ids = []

        async def fixture(i, already_synced=False, goal=1):
            project = await pool.fetchval("INSERT INTO network_instances(owner_id,name) VALUES($1,'Fixture') RETURNING id", OWNER)
            project_ids.append(project)
            nd = await pool.fetchval("""
                INSERT INTO network_nodes(instance_id,node_type,label)
                VALUES($1,'channel','Confirmed fixture') RETURNING id
            """, project)
            topo = await network_builder.get_instance_detail(pool,OWNER,project)
            params = {"instance_id":project,"account_id":aid,"topology_digest":network_builder.deployment_topology_digest(topo)}
            # Model the production retry starting with an already-durable
            # receipt, never create a resource or schedule a second send.
            oid = await pool.fetchval("""
                INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items)
                VALUES($1,'deploy_network','pending',$2::jsonb,$3,0) RETURNING id
            """,OWNER,json.dumps(params),goal)
            pending_ids.append(oid)
            await pool.execute("""
                UPDATE network_nodes SET status='creation_unconfirmed',
                    config=jsonb_build_object('creation_operation',$2::bigint,'creation_account',$3::bigint)
                WHERE id=$1
            """,nd,oid,aid)
            await pool.execute("""
                INSERT INTO project_create_receipts(node_id,project_id,owner_id,op_id,account_id,
                       target_id,title,asset_type,access_hash)
                VALUES($1,$2,$3,$4,$5,$6,'Confirmed fixture','channel',5)
            """,nd,project,OWNER,oid,aid,TARGET+i)
            if already_synced:
                await pool.execute("""
                    INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,access_hash,type)
                    VALUES($1,$2,$3,'Newer synced title',19,'channel')
                """,OWNER,aid,TARGET+i)
            return oid, project, nd

        async def attempt(handler, i, rtt, *, worker=None, journal_rtt=0, goal=1,
                          plain_reply=False, expected_coverage=0, expected_status="done",
                          progress_rtt=0, expected_progress=0, late_close=None):
            oid, _, nd = await fixture(i,already_synced=i%2==1,goal=goal)

            class JournalMeter:
                coverage_reads = 0
                progress_reads = 0

                def __getattr__(self, name):
                    return getattr(pool, name)

                async def fetchrow(self, sql, *args, **kwargs):
                    if "count(DISTINCT target)" in sql and "FROM operation_log" in sql:
                        self.coverage_reads += 1
                        if journal_rtt:
                            await asyncio.sleep(journal_rtt)
                    if sql.startswith("SELECT done_items, total_items FROM operation_queue WHERE id=$1"):
                        self.progress_reads += 1
                        if progress_rtt:
                            await asyncio.sleep(progress_rtt)
                    evidence = await pool.fetchrow(sql, *args, **kwargs)
                    if late_close and sql.startswith("SELECT status, done_items, total_items FROM operation_queue"):
                        assert (evidence["status"], evidence["done_items"], evidence["total_items"]) == ("running", 1, 1)
                        if late_close == "cancelled":
                            await pool.execute(
                                "UPDATE operation_queue SET status='cancelled',finished_at=now() "
                                "WHERE id=$1 AND owner_id=$2", oid, OWNER)
                        else:
                            await pool.execute(
                                "UPDATE operation_queue SET claimed_by='fixture-successor',started_at=clock_timestamp() "
                                "WHERE id=$1 AND owner_id=$2", oid, OWNER)
                    return evidence

            def dispatch(kind):
                normal = current_dispatch(kind)
                if not plain_reply or kind != "deploy_network":
                    return normal

                async def unmarked(*args, **kwargs):
                    # Same result data is not evidence of this internal branch.
                    return dict(await normal(*args, **kwargs))

                return unmarked

            monkeypatch.setattr(w,"handler_for",dispatch)
            monkeypatch.setattr(w,"_run_op_task",worker if worker is not None else current_worker)
            observed = JournalMeter()
            phase = []

            async def measured(conn,*args):
                meter = Meter(conn,rtt)
                start=time.perf_counter()
                result=await handler(meter,*args)
                phase.append((meter.calls,(time.perf_counter()-start)*1000))
                return result

            monkeypatch.setattr(w,"_restore_project_create_receipt",measured)
            before=time.perf_counter()
            await w._process_pending(observed,None,slot_cap=1)
            task, = [t for t in w._active_op_tasks if t.get_name()==f"op:{oid}"]
            await asyncio.wait_for(asyncio.shield(task),5)
            wall=(time.perf_counter()-before)*1000
            result=await pool.fetchrow("""
                SELECT status,done_items,result,claimed_by,
                  1000*EXTRACT(EPOCH FROM (started_at-created_at))::float AS wait_ms,
                  1000*EXTRACT(EPOCH FROM (finished_at-started_at))::float AS service_ms
                FROM operation_queue WHERE id=$1
            """,oid)
            assert (result["status"],result["done_items"])==(expected_status,1),dict(result)
            if late_close:
                assert result["result"] is None, dict(result)
                if late_close != "cancelled":
                    assert result["claimed_by"] == "fixture-successor"
                assert observed.progress_reads == 0 and observed.coverage_reads == 0
                assert await pool.fetchval("SELECT ref_id FROM network_nodes WHERE id=$1",nd)==TARGET+i
                return
            persisted=json.loads(result["result"])
            assert persisted["status"] == expected_status
            assert set(persisted) == {"status", "created", "ok", "failed", "summary",
                                      "total", "duration_s", "op_type"}
            assert observed.coverage_reads == expected_coverage
            assert observed.progress_reads == expected_progress
            assert await pool.fetchval("SELECT ref_id FROM network_nodes WHERE id=$1",nd)==TARGET+i
            assert not await pool.fetchval("SELECT count(*) FROM project_create_receipts WHERE node_id=$1",nd)
            expected=("Newer synced title",19) if i%2==1 else ("Confirmed fixture",5)
            assert tuple(await pool.fetchrow("""
                SELECT title,access_hash FROM managed_channels WHERE owner_id=$1 AND channel_id=$2
            """,OWNER,TARGET+i)) == expected
            statements, elapsed = phase[0]
            assert statements==(5 if handler is old else 1)
            assert len(phase)==1
            return {"poll_to_task_exit":wall,"receipt_phase":elapsed,
                    "dispatch_wait":result["wait_ms"],"claimed_to_terminal":result["service_ms"],
                    "queue_to_terminal":result["wait_ms"]+result["service_ms"]}

        try:
            if old:
                rec = []
                i = 0
                for rtt in (0,.02):
                    runs = {"old":[], "new":[]}
                    for j in range(12):
                        order=[("old",old),("new",new)]
                        for name,version in (order if j%2==0 else order[::-1]):
                            runs[name].append(await attempt(version,i,rtt))
                            i+=1
                    rec.append({"per_receipt_statement_rtt_ms":rtt*1000,"versions":{
                        name:{k:summarize([row[k] for row in rows]) for k in rows[0]}
                        for name,rows in runs.items()
                    }})
                print("RECEIPT_BENCH",json.dumps(rec))
            else:
                await attempt(new,0,0)
                await attempt(new,1,0)
            await attempt(new,200,0,goal=2,expected_coverage=1,expected_status="partial",expected_progress=1)
            await attempt(new,201,0,plain_reply=True,expected_coverage=1,expected_progress=1)
            await attempt(new,202,0,late_close="cancelled",expected_status="cancelled")
            await attempt(new,203,0,late_close="adopted",expected_status="running")
            if previous_worker:
                for simulated in (0,.02):
                    pair = {"old":[],"new":[]}
                    for j in range(12):
                        order=[("old",previous_worker,1),("new",current_worker,0)]
                        for idx,(name,version,reads) in enumerate(order if j%2==0 else order[::-1]):
                            i=300+(100 if simulated else 0)+j*2+idx
                            saved=await attempt(new,i,0,worker=version,journal_rtt=simulated,
                                                expected_coverage=reads, expected_progress=reads)
                            pair[name].append(saved["queue_to_terminal"])
                    print("RECEIPT_FINAL_BENCH",{"coverage_rtt_ms":simulated*1000,
                          **{name:summarize(values) for name,values in pair.items()}})
            if previous_progress_worker:
                for simulated in (0, .02):
                    pair = {"old": [], "new": []}
                    for j in range(12):
                        order = [("old", previous_progress_worker, 1), ("new", current_worker, 0)]
                        for idx, (name, version, reads) in enumerate(order if j % 2 == 0 else order[::-1]):
                            i = 600 + (100 if simulated else 0) + j * 2 + idx
                            saved = await attempt(new, i, 0, worker=version, progress_rtt=simulated,
                                                  expected_progress=reads)
                            pair[name].append(saved["queue_to_terminal"])
                    print("RECEIPT_PROGRESS_BENCH", {"progress_rtt_ms": simulated * 1000,
                          **{name: summarize(values) for name, values in pair.items()}})
            assert await pool.fetchval("""
                SELECT title FROM managed_channels WHERE owner_id=$1 AND channel_id=$2
            """,OUTSIDER,TARGET)=="foreign synchronous card"

            # Explicitly demonstrate full rollback if the last required step
            # is suppressed after the catalogue and marker writes were staged.
            oid, project, nd = await fixture(99)
            stamp = await pool.fetchval("""
                UPDATE operation_queue SET status='running',started_at=now(),claimed_by=$2
                WHERE id=$1 RETURNING started_at
            """,oid,w._WORKER_ID)
            await pool.execute("""
                CREATE FUNCTION synthetic_skip_receipt_progress() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN
                    IF NEW.owner_id=95347211 AND NEW.done_items>OLD.done_items THEN
                        RETURN NULL;
                    END IF;
                    RETURN NEW;
                END $$;
                CREATE TRIGGER synthetic_skip_receipt_progress BEFORE UPDATE OF done_items ON operation_queue
                    FOR EACH ROW EXECUTE FUNCTION synthetic_skip_receipt_progress();
            """)
            with pytest.raises(RuntimeError,match="неполная запись"):
                await w._project_effect_gate(pool,oid,OWNER,stamp,
                        lambda conn: new(conn,OWNER,project,oid,aid))
            assert await pool.fetchval("SELECT ref_id FROM network_nodes WHERE id=$1",nd) is None
            assert await pool.fetchval("SELECT count(*) FROM project_create_receipts WHERE node_id=$1",nd)==1
            assert not await pool.fetchval("""
                SELECT count(*) FROM managed_channels WHERE owner_id=$1 AND channel_id=$2
            """,OWNER,TARGET+99)
            assert await pool.fetchval("SELECT done_items FROM operation_queue WHERE id=$1",oid)==0
        finally:
            await pool.execute("DROP FUNCTION IF EXISTS synthetic_skip_receipt_progress() CASCADE")
            await pool.execute("DELETE FROM operation_queue WHERE id=ANY($1::int[])",pending_ids)
            await pool.execute("DELETE FROM network_instances WHERE id=ANY($1::int[])",project_ids)
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=ANY($1::bigint[])",[OWNER,OUTSIDER])
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])",[aid,far_aid])
            w.init_op_worker_pool(None)
