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
            live = await (await client.get(path + "?view=live", headers=own)).json()
            assert "journal_pruned" not in live
            assert live["targets"] == healthy["targets"]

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
