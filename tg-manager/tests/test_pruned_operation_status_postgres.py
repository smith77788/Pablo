"""A retained operation card must not turn discarded detail into a new result."""
import json

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER = 91231041
OTHER = OWNER + 1
SUMMARY = "Сохранённый итог: 3 успешные проверки, 1 ошибка."


@pytest.mark.parametrize(("residual", "stopped"), [(True, False), (False, False), (True, True)])
@pytest.mark.asyncio
async def test_pruned_journal_cannot_replace_the_saved_outcome(
    migrated_local_dsn, monkeypatch, residual, stopped
):
    secret = "1:synthetic-owner-journal-prune"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    own = {"Authorization": "Bearer " + make_token(OWNER, secret)}
    foreign = {"Authorization": "Bearer " + make_token(OTHER, secret)}
    conn = await asyncpg.connect(migrated_local_dsn)
    try:
        acc_id = await conn.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str) "
            "VALUES($1,'+15550000001','synthetic-not-a-session') RETURNING id", OWNER,
        )
        op_id = await conn.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items,result,params) "
            "VALUES($1,$2,$3,4,4,$4::jsonb,$5::jsonb) RETURNING id",
            OWNER, "global_presence_channel" if stopped else "check_accounts_health",
            "cancelled" if stopped else "done", json.dumps({"summary": SUMMARY, "ok": 3, "failed": 1}),
            json.dumps({"account_ids": [acc_id]}),
        )
        await conn.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status,message,acc_id) "
            "VALUES($1,1,'synthetic-health-fixture','ok','residual row',$2)", op_id, acc_id,
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, conn)
        async with TestClient(TestServer(app)) as client:
            path = f"/api/miniapp/operation/{op_id}"
            resp = await client.get(path, headers=own)
            healthy = await resp.json()
            assert resp.status == 200, healthy
            assert healthy["targets"] is not None
            assert healthy["last_event"]["message"] == "residual row"
            assert healthy["executors"][0]["outcome"]["ok"] == 1

            healthy_log = await client.get(path + "/log", headers=own)
            assert healthy_log.status == 200 and (await healthy_log.json())["total"] == 1
            healthy_export = await client.get(path + "/log.csv", headers=own)
            assert healthy_export.status == 200 and "residual row" in await healthy_export.text()

            # The maintenance marker commits before a batch delete; test both
            # sides of that boundary with the same saved operation.
            await conn.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", op_id)
            if not residual:
                await conn.execute("DELETE FROM operation_log WHERE op_id=$1", op_id)
            for segment in ("", "?view=live"):
                resp = await client.get(path + segment, headers=own)
                body = await resp.json()
                assert resp.status == 200, body
                assert body["targets"] is None, body.get("targets")
                assert body["journal_pruned"] is True
                assert body["done_items"] == 4
                assert body["lifecycle"] == ("stopped" if stopped else "done")
                assert "last_event" not in body
                assert not body.get("journal_unavailable")
                assert (await client.get(path + segment, headers=foreign)).status == 404
            detail = await (await client.get(path, headers=own)).json()
            assert detail["summary"] == SUMMARY
            assert detail["executors"][0]["id"] == acc_id
            assert detail["executors"][0]["outcome"] is None
            assert detail["err_cnt"] is None and not detail["retry_targets_ok"]
            assert not any(a["fn"] == "retryOp" for a in detail["quick_actions"])
            lines = detail["screen"]["outcome"]["lines"]
            assert any("Срок хранения" in line for line in lines), lines
            assert not any("Выполнено:" in line for line in lines)
            if stopped:
                assert any("исполнитель подтвердил остановку" in line for line in lines)
            assert (await client.get(path)).status == 401
            for suffix in ("/log", "/log?status=ok", "/log?q=residual"):
                resp = await client.get(path + suffix, headers=own)
                journal = await resp.json()
                assert resp.status == 200 and journal["journal_pruned"] is True
                assert journal["logs"] == []
                assert journal["counts"] == {} and journal["outcomes"] == []
                assert journal["total"] == 0 and journal["page"]["has_more"] is False
            for suffix in ("/log.csv", "/log.csv?status=error"):
                exported = await client.get(path + suffix, headers=own)
                assert exported.status == 410
                assert "Срок хранения" in (await exported.json())["error"]
                assert "Content-Disposition" not in exported.headers
                assert (await client.get(path + suffix, headers=foreign)).status == 404
            assert (await client.get(path + "/log", headers=foreign)).status == 404
            assert await conn.fetchval(
                "SELECT count(*) FROM operation_log WHERE op_id=$1", op_id
            ) == int(residual)

    finally:
        await conn.close()



@pytest.mark.asyncio
async def test_snapshot_and_optional_untouched_count_do_not_mix_across_retention(
    migrated_local_dsn, monkeypatch
):
    secret = "1:synthetic-journal-retention-race"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    auth = {"Authorization": "Bearer " + make_token(OWNER, secret)}
    conn = await asyncpg.connect(migrated_local_dsn)
    try:
        op_id = await conn.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status) "
            "VALUES($1,'check_accounts_health','done') RETURNING id", OWNER,
        )
        await conn.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status,message) "
            "VALUES($1,1,'неизменный снимок','ok','синтетический итог')", op_id,
        )
        calls = 0

        async def count_after_prune(pool, op, kind):
            nonlocal calls
            calls += 1
            assert (op, kind) == (op_id, "check_accounts_health")
            await pool.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", op)
            await pool.execute("DELETE FROM operation_log WHERE op_id=$1", op)
            return 2

        monkeypatch.setattr(mini_app_operations, "_untouched_count", count_after_prune)
        app = web.Application()
        mini_app_operations.setup_routes(app, conn)
        async with TestClient(TestServer(app)) as client:
            path = f"/api/miniapp/operation/{op_id}"
            rsp = await client.get(path + "/log", headers=auth)
            before = await rsp.json()
            assert rsp.status == 200 and before["journal_pruned"] is False
            assert before["counts"] == {"ok": 1}
            assert [row["target"] for row in before["logs"]] == ["неизменный снимок"]
            assert not any(row["code"] == "untouched" for row in before["outcomes"])
            after = await (await client.get(path + "/log", headers=auth)).json()
            assert after["journal_pruned"] is True and after["logs"] == []
            assert calls == 1
            assert (await client.get(path + "/log.csv", headers=auth)).status == 410
    finally:
        await conn.close()


def test_pruned_card_distinguishes_retention_from_outage_in_chromium():
    import os
    from pathlib import Path
    import shutil
    import subprocess

    if not shutil.which("node") or not all(
        Path(os.getenv(k, "")).is_file() for k in ("PLAYWRIGHT_JS", "CHROME_BIN")
    ):
        pytest.skip("requires test Chromium and Playwright")
    script = Path(__file__).parents[1] / "deploy/scripts/check_pruned_op_result_dom.mjs"
    subprocess.run(["node", str(script)], check=True, timeout=45)


# Unrepresentable retry references must not abort PostgreSQL journal maintenance.
async def _retry_operation(pool, status, parent=None, op_id=None):
    return await pool.fetchval(
        """INSERT INTO operation_queue(id,owner_id,op_type,status,params,created_at,finished_at)
           VALUES (COALESCE($3::integer,nextval('operation_queue_id_seq')::integer),
                   9724512,'check_accounts_health',$1,$2,
                   now() - interval '45 days', now() - interval '40 days')
           RETURNING id""",
        status, json.dumps({"retry_of_op": parent}) if parent is not None else "{}", op_id,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("nested, malformed", [
    (False, 9223372036854775808),
    (True, "9" * 1000),
])
async def test_bad_reference_does_not_block_prune_or_drop_valid_receipt(migrated_local_dsn, nested, malformed):
    from services import db_maintenance

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        ordinary = await _retry_operation(pool, "done")
        ancestor = await _retry_operation(pool, "partial", op_id=2147483647)
        for op in (ordinary, ancestor):
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'fixture','ok')", op,
            )
        # Legacy links with leading zeroes were readable before and must remain protected.
        await _retry_operation(pool, "running", "0" * 60 + str(ancestor))
        if nested:
            intermediate = await _retry_operation(pool, "partial", malformed)
            await _retry_operation(pool, "running", intermediate)
        else:
            await _retry_operation(pool, "running", malformed)

        assert await db_maintenance._prune_operation_log(pool) == (1, None)
        rows = await pool.fetch(
            """SELECT id,journal_pruned,(SELECT count(*) FROM operation_log WHERE op_id=q.id) AS receipts
               FROM operation_queue q WHERE id=ANY($1::integer[]) ORDER BY id""",
            [ordinary, ancestor],
        )
        assert [tuple(r) for r in rows] == [(ordinary, True, 0), (ancestor, False, 1)]
