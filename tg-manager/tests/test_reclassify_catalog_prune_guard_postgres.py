"""Catalog-only updates with a fake dialog source, never a live Telegram action."""
import ast
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["incomplete", "cap", "known", "complete", "cancel", "successor", "initial_successor", "member_counts", "member_counts_unavailable"])
async def test_catalog_never_prunes_on_ambiguous_or_stale_evidence(monkeypatch, case):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("local disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from database import db
    from services import account_manager, op_worker as w, operation_bus, session_simulator

    async def noop(*args, **kwargs):
        return False

    def forbidden(*args, **kwargs):
        pytest.fail("no real clients allowed in this fixture")

    owner, other, entity = 9714311, 9714312, 612007006
    needs_members = case in {"member_counts", "member_counts_unavailable"}
    monkeypatch.setenv("OP_SHARDED_EXECUTOR","0")
    monkeypatch.setattr(db, "notify_if_enabled",noop)
    monkeypatch.setattr(w,"_notify_operation_accepted",noop)
    monkeypatch.setattr(session_simulator,"short_pause",noop)
    monkeypatch.setattr(account_manager,"_make_client",forbidden)

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        accounts = []
        op_ids = []
        w.init_op_worker_pool(pool)
        try:
            for uid, label in [(owner, "one"), (owner, "two"), (other, "outsider")]:
                accounts.append(await pool.fetchval("""
                    INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status)
                    VALUES($1,$2,'synthetic-session',TRUE,'active') RETURNING id
                """,uid,label))
            for uid, account, has_rights in [(owner,accounts[0],case=="known"),(other,accounts[2],True)]:
                await pool.execute("""
                    INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,access_hash,is_admin,is_creator,members_count)
                    VALUES($1,$2,$3,'fixture card','channel',1,$4,$4,12)
                """,uid,account,entity,has_rights)
            # Общая база части прогона: другие тесты оставляют свои ожидающие операции
            # (например, business_bot_connect нового аккаунта). При slot_cap=1 воркер
            # взял бы их вместо нашей — гасим чужие хвосты до запуска.
            await pool.execute(
                "UPDATE operation_queue SET status='cancelled' WHERE status='pending'")
            op_id = await pool.fetchval("""
                INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items)
                VALUES($1,'reclassify_channels','pending',$2::jsonb,2,0) RETURNING id
            """,owner,json.dumps({"prune": not needs_members}))
            op_ids.append(op_id)
            observed = []
            count_reads = []

            def dialog(target, title, members):
                return {"id":target,"title":title,"type":"channel","access_hash":1,
                        "members":members,"is_admin":False,"is_creator":False}

            async def replace_attempt():
                await pool.execute("""
                    UPDATE operation_queue SET claimed_by='successor',started_at=clock_timestamp(),
                        total_items=77,done_items=41 WHERE id=$1
                """,op_id)

            async def fake_dialogs(*args, limit, _acc):
                assert limit==300 and _acc["owner_id"]==owner
                observed.append(_acc["id"])
                if case=="cancel" and len(observed)==2:
                    assert await operation_bus.cancel(pool,op_id,owner)
                if case=="successor" and len(observed)==2:
                    await replace_attempt()
                if case=="incomplete" and _acc["id"]==accounts[1]:
                    return [dialog(entity+1,"unrelated catalogue card",4)]
                rows=[dialog(entity,"fresh card",0 if needs_members else 12)]
                if case=="cap" and _acc["id"]==accounts[1]:
                    rows += [dialog(entity+i,"fixture",4) for i in range(1,300)]
                return rows

            async def fake_members(_session, peers, *, _acc, limit):
                assert needs_members
                assert _acc["owner_id"] == owner and _acc["id"] in accounts[:2]
                assert list(peers) == [entity]
                count_reads.append(tuple(peers))
                if case == "member_counts_unavailable":
                    return {}
                return {entity: {"members_count": 19}, entity + 50: {"members_count": 99}}

            monkeypatch.setattr(account_manager,"get_dialogs",fake_dialogs)
            monkeypatch.setattr(account_manager,"get_channels_full_info",fake_members)
            prior=os.getenv("INFRAGRAM_CATALOG_PRUNE_BASELINE")
            if prior and case=="incomplete":
                node=next(n for n in ast.parse(Path(prior).read_text()).body
                          if isinstance(n,ast.AsyncFunctionDef) and n.name=="_exec_reclassify_channels")
                namespace=vars(w).copy()
                exec(compile(ast.Module(body=[node],type_ignores=[]),prior,"exec"),namespace)
                monkeypatch.setattr(w,"handler_for",lambda _:namespace[node.name])

            class Meter:
                members=0

                def __getattr__(self, key):
                    return getattr(pool,key)

                async def execute(self, sql, *args, **kw):
                    if case=="initial_successor" and "SET total_items=$1 WHERE id=$2" in sql:
                        await replace_attempt()
                    if "SET members_count=i.members_count" in sql:
                        self.members+=1
                    return await pool.execute(sql,*args,**kw)

                async def fetchrow(self, sql, *args, **kw):
                    if "WITH owned_counts AS MATERIALIZED" in sql:
                        self.members += 1
                    return await pool.fetchrow(sql, *args, **kw)

            meter=Meter()
            await w._process_pending(meter,None,slot_cap=1)
            task, = [t for t in w._active_op_tasks if t.get_name()==f"op:{op_id}"]
            await asyncio.wait_for(asyncio.shield(task),8)
            assert set(observed)==set(accounts[:2])
            record=await pool.fetchrow("""SELECT status,result,claimed_by FROM operation_queue WHERE id=$1""",op_id)
            resource=await pool.fetchrow("""
                SELECT title,is_admin,is_creator,members_count FROM managed_channels WHERE owner_id=$1 AND channel_id=$2
            """,owner,entity)
            outsider = await pool.fetchrow(
                "SELECT title, members_count FROM managed_channels WHERE owner_id=$1 AND channel_id=$2",
                other, entity,
            )
            assert tuple(outsider) == ("fixture card", 12)
            if case=="complete":
                assert resource is None, resource
            else:
                assert resource is not None, "insufficient or stopped observation must not drop user's catalogue row"
            if case in {"successor", "initial_successor"}:
                assert resource["title"]=="fixture card"
                assert tuple(record)==("running",None,"successor")
                counts = await pool.fetchrow(
                    "SELECT total_items,done_items FROM operation_queue WHERE id=$1", op_id)
                assert tuple(counts)==(77,41), "the old attempt changed the successor's counters"
                return
            result=json.loads(record["result"])
            assert record["status"]==({"incomplete":"partial","cap":"partial","cancel":"cancelled","member_counts_unavailable":"partial"}.get(case,"done")),result
            if case=="cancel":
                assert resource["title"]=="fixture card"
                assert await pool.fetchval(
                    "SELECT done_items FROM operation_queue WHERE id=$1", op_id) == 1
                return
            assert result["foreign_removed"]==(1 if case=="complete" else 0)
            if case=="known":
                assert resource["is_admin"] and resource["is_creator"]
                assert "Ранее подтверждённые права сохранены: 1" in result["summary"]
            if case in {"incomplete","cap"}:
                assert result["roles_unconfirmed"] >= 1
            if case == "member_counts_unavailable":
                assert count_reads == [(entity,)]
                assert meter.members == 0 and resource["members_count"] == 12
                assert result["members_refreshed"] == 0
                assert "без подтверждённого числа участников: 1" in result["summary"]
            elif case == "member_counts":
                assert count_reads == [(entity,)]
                assert meter.members == 1
                assert result["members_refreshed"] == 1
                assert resource["members_count"] == 19
                assert not await pool.fetchval(
                    "SELECT 1 FROM managed_channels WHERE owner_id=$1 AND channel_id=$2", owner, entity + 50,
                )
            else:
                assert count_reads == []
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=ANY($1::int[])",op_ids)
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=ANY($1::bigint[])",[owner,other])
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])",accounts)
            w.init_op_worker_pool(None)
