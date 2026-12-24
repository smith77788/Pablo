"""Owner-scoped account catalogue uses actual PostgreSQL and a signed local route."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_accounts, mini_app_api
from services.mini_app_auth import make_token

OWNER, OTHER = 9717291, 9717292
ACCOUNT, EMPTY = 2574191, 2574192
WIDE = 9007199254741187
KEY = "synthetic-account-bots-route-signing-key"


def _fixture_app(monkeypatch, pool):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: KEY)
    app = web.Application()
    mini_app_accounts.setup_routes(app, pool)
    return app


async def _get(client, account, actor=OWNER):
    headers = {"Authorization": f"Bearer {make_token(actor, KEY)}"} if actor else {}
    async with client.get(f"/api/miniapp/account/{account}/bots", headers=headers) as reply:
        return reply.status, await reply.json()


@pytest.mark.asyncio
async def test_account_bot_catalogue_keeps_exact_identity_and_real_total(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
        try:
            await pool.execute("""
                INSERT INTO tg_accounts(id,owner_id,phone,session_str)
                VALUES ($1,$3,'fixture-one','synthetic'),($2,$3,'fixture-empty','synthetic')
            """, ACCOUNT, EMPTY, OWNER)
            await pool.execute("""
                INSERT INTO managed_bots(bot_id, token, username, added_by, acc_id, added_at)
                SELECT 2010900000000+g, 'ab0915-synthetic-' || g, 'acbots91_' || g, $1, $2, now()-interval '1 day'
                  FROM generate_series(1,500) g
            """, OWNER, ACCOUNT)
            await pool.execute("""
                INSERT INTO managed_bots(bot_id,token,username,added_by,acc_id,deleted_at)
                VALUES ($1,'private-token-wide','fixture_exact_wide',$3,$4,NULL),
                       ($2,'private-token-foreign','foreign_bot',$5,$4,NULL),
                       ($2+1,'private-token-deleted','deleted_bot',$3,$4,now()),
                       ($2+2,'private-token-unbound','unbound_bot',$3,NULL,NULL)
            """, WIDE, 9007199254741200, OWNER, ACCOUNT, OTHER)
            class ReadCounter:
                calls = 0

                async def fetch(self, query, *args):
                    self.calls += 1
                    return await pool.fetch(query, *args)

            counted = ReadCounter()
            async with TestClient(TestServer(_fixture_app(monkeypatch, counted))) as c:
                assert (await _get(c, ACCOUNT, actor=None))[0] == 401
                status, own = await _get(c, ACCOUNT)
                assert status == 200 and own["account_id"] == ACCOUNT and own["total"] == 501
                assert counted.calls == 1, "one snapshot and no second count query"
                assert own["page"] == {"limit": 500, "shown": 500, "has_more": True}
                assert len(own["bots"]) == 500
                first = own["bots"][0]
                assert first["bot_id"] == WIDE and first["bot_id_text"] == str(WIDE)
                assert first["username"] == "fixture_exact_wide"
                assert "private-token" not in repr(own)
                assert not {"foreign_bot", "deleted_bot", "unbound_bot"} & {b["username"] for b in own["bots"]}
                denied = await _get(c, ACCOUNT, actor=OTHER)
                absent = await _get(c, EMPTY+1, actor=OTHER)
                assert denied == absent and denied[0] == 404 and "bots" not in denied[1]
                assert (await _get(c, EMPTY)) == (200, {
                    "account_id": EMPTY, "bots": [], "total": 0,
                    "page": {"limit": 500, "shown": 0, "has_more": False},
                })
                await pool.execute("UPDATE tg_accounts SET owner_id=$2 WHERE id=$1", ACCOUNT, OTHER)
                assert await _get(c, ACCOUNT) == denied
                status, transferred = await _get(c, ACCOUNT, actor=OTHER)
                assert status == 200 and transferred["total"] == 1
                assert [bot["username"] for bot in transferred["bots"]] == ["foreign_bot"]
        finally:
            await pool.execute(
                "DELETE FROM managed_bots WHERE added_by=ANY($1::bigint[]) "
                "AND ((bot_id BETWEEN 2010900000001 AND 2010900000500) OR bot_id = ANY($2::bigint[]))",
                [OWNER, OTHER], [WIDE, 9007199254741200, 9007199254741201, 9007199254741202],
            )
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=ANY($1::bigint[]) AND id=ANY($2::int[])",
                               [OWNER, OTHER], [ACCOUNT, EMPTY])


@pytest.mark.asyncio
async def test_account_bot_catalogue_reports_storage_failure_not_empty(monkeypatch):
    class Unavailable:
        async def fetch(self, *_args, **_kwargs):
            raise OSError("fixture private store error")

        async def fetchval(self, *_args, **_kwargs):
            raise OSError("fixture private store error")

    async with TestClient(TestServer(_fixture_app(monkeypatch, Unavailable()))) as c:
        status, body = await _get(c, ACCOUNT)
        assert status == 503
        assert "bots" not in body and "fixture private" not in repr(body)
        assert (await _get(c, "2147483648"))[0] == 400

def _run_mobile_bot_views(pattern: str) -> None:
    if not shutil.which("node"):
        pytest.skip("browser check requires Node.js")
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run(
        ["node", "--test", "--test-reporter=tap", f"--test-name-pattern={pattern}",
         "deploy/scripts/check_bot_card_identity_dom.mjs"],
        cwd=root, capture_output=True, text=True, timeout=240,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    passed = re.search(r"^# pass (\d+)$", out.stdout, re.M)
    assert passed and int(passed.group(1)) > 0, out.stdout


def test_account_bot_catalogue_uses_the_current_phone_screen():
    _run_mobile_bot_views(r"^(?:320|390)px: (?!.*funnel)")


def test_bot_funnel_list_and_create_keep_the_current_phone_screen():
    _run_mobile_bot_views(r"^(?:(?:320|390)px: .*funnel|an (?:unconfirmed|identical) funnel)")


def test_funnel_detail_keeps_the_current_phone_screen():
    _run_mobile_bot_views("funnel-detail:")


def test_funnel_copy_keeps_the_current_phone_screen():
    _run_mobile_bot_views("funnel-copy:")


def test_funnel_step_mutations_keep_the_current_phone_screen():
    _run_mobile_bot_views("funnel-steps:")
