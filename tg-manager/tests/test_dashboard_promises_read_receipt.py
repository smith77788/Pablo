"""Signed actual owner-scoped promises reads; an outage isn't a clean dashboard."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.browser_env import browser_missing_reason

ROOT = Path(__file__).resolve().parents[1]
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 819600921
OTHER = OWNER + 1
SECRET = "synthetic-read-failure-marker-not-for-logs"
DIAG = "promises_unavailable"
OURS = "promises_ours_overdue"
THEIRS = "promises_theirs_overdue"


@pytest_asyncio.fixture
async def snapshots(monkeypatch):
    if not DSN:
        pytest.skip("disposable PostgreSQL required")
    from urllib.parse import urlsplit
    assert urlsplit(DSN).hostname == "127.0.0.1"
    from services import mini_app_api, mini_app_dashboard, mini_app_promises, results_summary
    from services.mini_app_auth import make_token

    key = "1:synthetic-promises-attention-no-real-data"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=6)

    class ReadPool:
        fail = False
        fail_today = False

        def __getattr__(self, name):
            return getattr(pool, name)

        async def fetch(self, sql, *args):
            if (self.fail or (self.fail_today and "p.due_at >= $2" in sql)) and "FROM crm_promises p" in sql and "GROUP BY 1" in sql:
                raise asyncpg.PostgresConnectionError(SECRET)
            return await pool.fetch(sql, *args)

    wrapped = ReadPool()
    app = web.Application()
    mini_app_dashboard.setup_routes(app, wrapped)
    mini_app_promises.setup_routes(app, wrapped)
    auth = lambda owner: {"Authorization": "Bearer " + make_token(owner, key)}
    prefix = "/api/miniapp/dashboard/"
    result = {}
    query_id = uuid4().hex

    try:
        async with TestClient(TestServer(app)) as client:
            async def get(which, name, owner=OWNER, status=200, signed=True):
                url = ("/api/miniapp/summary" if which == "summary" else
                       "/api/miniapp/promises" if which == "promises" else prefix+which)
                response = await client.get(url+"?fixture="+query_id+name,
                                            headers=auth(owner) if signed else {})
                assert response.status == status
                return await response.json()

            await get("attention", "unsigned", status=401, signed=False)
            result["empty"] = await get("attention", "empty")
            wrapped.fail = True
            result["failed"] = await get("attention", "failed")
            result["live_failed"] = await get("live", "failed")
            result["summary_failed"] = await get("summary", "failed")
            result["bot_failed"] = results_summary.bot_text(result["summary_failed"])
            wrapped.fail = False

            contact = []
            for uid in (OWNER, OWNER, OTHER):
                contact.append(await pool.fetchval(
                    "INSERT INTO unified_contacts(owner_id,display_name) "
                    "VALUES($1,'Synthetic fixture') RETURNING id", uid))
            for uid, cid, who, status, due, serial in (
                (OWNER, contact[0], "us", "open", -3, 1),
                (OWNER, contact[0], "us", "open", -2, 2),
                (OWNER, contact[1], "us", "open", -1, 3),
                (OWNER, contact[1], "client", "open", -4, 4),
                (OWNER, contact[1], "client", "done", -5, 5),
                (OWNER, contact[1], "client", "open", 2, 6),
                (OWNER, contact[1], "us", "cancelled", -5, 7),
                (OTHER, contact[2], "us", "open", -3, 8),
            ):
                await pool.execute(
                    "INSERT INTO crm_promises(owner_id,contact_id,who,text,due_at,status,fingerprint) "
                    "VALUES($1,$2,$3,'Synthetic promise',now()+make_interval(days=>$4),$5,$6)",
                    uid, cid, who, due, status, f"fixture-{serial}")
            result["success"] = await get("attention", "success")
            wrapped.fail_today = True
            result["today_failed"] = await get("attention", "today_failed")
            wrapped.fail_today = False
            result["other"] = await get("attention", "other", owner=OTHER)
            await get("promises", "unsigned", status=401, signed=False)
            result["promises_list"] = await get("promises", "success")
            result["promises_other"] = await get("promises", "other", owner=OTHER)
            await pool.execute(
                "INSERT INTO operation_queue(owner_id,op_type,status,label,finished_at) "
                "VALUES($1,'fixture_type','failed','Synthetic operation',now())", OWNER)
            wrapped.fail = True
            result["partial"] = await get("attention", "partial")
            result["promises_list_partial"] = await get("promises", "partial")
            wrapped.fail = False
            result["recovered"] = await get("attention", "recovered")
            yield result
    finally:
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
        await pool.execute("DELETE FROM unified_contacts WHERE owner_id=ANY($1::bigint[])", [OWNER,OTHER])
        await pool.close()


def _by_kind(receipt):
    return {row["kind"]: row for row in receipt["items"]}


def _diagnostic(receipt):
    by = _by_kind(receipt)
    assert DIAG in by, "a failed promises read must not look like verified empty"
    d = by[DIAG]
    assert d["count"] == 0 and d["severity"] == "medium" and "action" not in d
    assert "Не удалось проверить" in d["title"] and "не подтверждено" in d["detail"]
    assert OURS not in by and THEIRS not in by
    assert SECRET not in json.dumps(receipt,ensure_ascii=False)
    return d


def test_signed_promises_distinguish_empty_and_unknown(snapshots, caplog):
    assert snapshots["empty"]["items"] == []
    assert snapshots["empty"]["high"] == snapshots["empty"]["total"] == 0
    diag = _diagnostic(snapshots["failed"])
    assert snapshots["failed"]["total"] == 1 and snapshots["failed"]["high"] == 0
    assert _diagnostic(snapshots["live_failed"]["attention"]) == diag
    summary = snapshots["summary_failed"]
    assert summary["attention_total"] == 1 and summary["attention"] == [diag]
    assert diag["title"] in snapshots["bot_failed"]
    assert "Ничего не требует внимания" not in snapshots["bot_failed"]
    assert all(SECRET not in r.getMessage() for r in caplog.get_records("setup"))
    assert SECRET not in caplog.text


def test_signed_promises_preserve_counts_partial_and_recovery(snapshots):
    own = _by_kind(snapshots["success"])
    assert own[OURS]["count"] == 3 and own[OURS]["severity"] == "high"
    assert "Людей ждёт 2" in own[OURS]["detail"]
    assert own[THEIRS]["count"] == 1 and own[THEIRS]["severity"] == "medium"
    assert "Людей 1" in own[THEIRS]["detail"]
    assert all(own[k]["action"]["screen"] == "promises" for k in (OURS,THEIRS))
    listed = snapshots["promises_list"]
    foreign_listed = snapshots["promises_other"]
    assert len(listed["items"]) == 7 and listed["broken"] == 4 and listed["broken_ours"] == 3
    assert len(foreign_listed["items"]) == 1 and foreign_listed["broken"] == 1
    assert {p["id"] for p in listed["items"]}.isdisjoint({p["id"] for p in foreign_listed["items"]})
    # The separately available list is not evidence that the aggregate succeeded.
    assert snapshots["promises_list_partial"] == listed
    assert DIAG not in own
    today_failed = _by_kind(snapshots["today_failed"])
    assert today_failed[OURS] == own[OURS] and today_failed[THEIRS] == own[THEIRS]
    assert today_failed[DIAG]["count"] == 0
    assert list(row["kind"] for row in snapshots["today_failed"]["items"]).count(DIAG) == 1
    assert SECRET not in json.dumps(snapshots["today_failed"], ensure_ascii=False)
    foreign = _by_kind(snapshots["other"])
    assert foreign[OURS]["count"] == 1 and THEIRS not in foreign
    _diagnostic(snapshots["partial"])
    partial = _by_kind(snapshots["partial"])
    assert partial["ops_failed"]["count"] == 1 and snapshots["partial"]["high"] == 1
    assert snapshots["partial"]["total"] == 2
    recovered = _by_kind(snapshots["recovered"])
    assert recovered[OURS]["count"] == 3 and recovered[THEIRS]["count"] == 1
    assert recovered["ops_failed"]["count"] == 1 and DIAG not in recovered


def test_mobile_promises_read_receipts(snapshots,tmp_path):
    reason = browser_missing_reason()
    if reason:
        if os.environ.get("CI"):
            pytest.fail(reason)
        pytest.skip(reason)
    from services import miniapp_lazy
    target=tmp_path/"app"
    miniapp_lazy.build_dir(str(ROOT/"mini_app"),str(target))
    receipt_file=tmp_path/"receipts.json"
    receipt_file.write_text(json.dumps(snapshots,ensure_ascii=False),encoding="utf-8")
    result=subprocess.run(
        ["node","deploy/scripts/check_dashboard_promises_receipt_dom.mjs",str(target),str(receipt_file)],
        cwd=ROOT,capture_output=True,text=True,timeout=120)
    assert result.returncode==0,result.stdout+result.stderr
    assert "Dashboard promises receipts 320/390 OK" in result.stdout
