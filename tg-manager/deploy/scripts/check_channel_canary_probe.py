"""Exercise one explicit owner-scoped read check on disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
from unittest.mock import patch

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from check_crm_read_path import ROOT, postgres

OWNER, OTHER = 301, 302
PATH = "/api/miniapp/channels/description_plan"


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-canary", "MANAGER_BOT_TOKEN": "1:synthetic-canary",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import channel_description_probe, mini_app_channels
    from services.mini_app_auth import make_token

    def auth(user):
        return {"Authorization": "Bearer " + make_token(user, os.environ["BOT_TOKEN"])}

    async with asyncpg.create_pool(dsn, min_size=2, max_size=12) as pool:
        await pool.execute("CREATE TABLE platform_users(user_id bigint PRIMARY KEY)")
        await pool.execute("INSERT INTO platform_users VALUES (301),(302)")
        for name in ("schema_v15.sql", "schema_v19.sql", "schema_v48.sql",
                     "schema_v193_channel_ownership.sql", "schema_v408_channel_description_intents.sql",
                     "schema_v409_channel_probe_budget.sql"):
            await pool.execute((ROOT / name).read_text())
        await pool.execute("""
            ALTER TABLE managed_channels ADD COLUMN about text;
            CREATE TABLE managed_bots(bot_id bigint PRIMARY KEY, added_by bigint, is_active boolean,
                                      token text, deleted_at timestamptz);
            INSERT INTO managed_bots VALUES (123456,301,true,'123456:fixture-credential1',NULL),
                                            (321456,302,true,'321456:fixture-credential2',NULL);
            INSERT INTO tg_accounts(id,owner_id,phone,session_str) VALUES (1,301,'a','fixture');
            INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,is_admin,is_creator,about)
              VALUES (301,1,101,'Пробный','channel',true,true,'Сохранённый снимок');
        """)
        app = web.Application()
        mini_app_channels.setup_routes(app, pool)
        calls = []
        outcome = {"status": "verified", "description": "Что видит Telegram"}
        block = False
        seen = asyncio.Event()
        release = asyncio.Event()

        async def fake_probe(token, bot, channel):
            assert token == "123456:fixture-credential1" and bot == 123456 and channel == 101
            calls.append((bot, channel))
            if block:
                seen.set()
                await release.wait()
            return dict(outcome)

        async with TestClient(TestServer(app)) as client:
            async def post(path, data, expected=200, who=OWNER):
                async with client.post(path, json=data, headers=auth(who) if who else {}) as res:
                    assert res.status == expected, (res.status, await res.text())
                    answer = await res.json()
                    assert "fixture-credential" not in str(answer) and "Что видит Telegram" not in str(answer)
                    if expected == 200:
                        assert res.headers["Cache-Control"] == "no-store"
                    return answer

            async def expire():
                await pool.execute(
                    "UPDATE channel_description_probe_budget SET blocked_until=now()-interval '1 second'"
                )

            async def plan(desired):
                draft = await post(PATH, {"channel_ids": ["101"], "value": desired})
                return PATH + "/" + draft["plan_id"]

            body = {"bot_id": "123456"}
            with patch.object(channel_description_probe, "probe", fake_probe):
                path = await plan("Стандарт сети")
                await post(path+"/probe", body, 401, who=None)
                await post(path+"/probe", {"bot_id": "https://example.invalid"}, 400)
                await post(path+"/probe", body, 404)  # canary not yet saved
                await post(path+"/save", {"stage": "canary"})
                await post(path+"/probe", body, 404, who=OTHER)
                await post(path+"/probe", {"bot_id": "321456"}, 404)
                assert not calls
                # Concurrent duplicate clicks and same bot on another plan share
                # the DB cooldown, not a Python-local cache.
                checks = await asyncio.gather(*(post(path+"/probe", body) for _ in range(12)))
                good = [r for r in checks if r["status"] == "verified"]
                assert len(calls) == len(good) == 1
                assert good[0]["comparison"] == "different" and good[0]["checked_at"]
                assert sum(r["reason"] == "local_cooldown" for r in checks) == 11
                assert all(r["telegram_changed"] is False for r in checks)
                await expire()
                outcome.update(status="rate_limited", retry_after=45)
                rate = await post(path+"/probe", body)
                assert rate["reason"] == "telegram_cooldown" and rate["retry_after"] == 45
                cooldown = await post(path+"/probe", body)
                assert cooldown["retry_after"] >= 44 and len(calls) == 2
                await expire()
                outcome.update(status="verified", description="Стандарт сети")
                same = await post(path+"/probe", body)
                assert same["comparison"] == "same" and not same["telegram_changed"]
                await expire()
                block = True
                pending = asyncio.create_task(post(path+"/probe", body))
                await asyncio.wait_for(seen.wait(), 5)
                newer = await plan("Более новое описание")
                await post(newer+"/save", {"stage": "canary"})
                release.set()
                after = await pending
                assert after["reason"] == "scope_changed" and after["comparison"] is None
                assert await pool.fetchval("SELECT about FROM managed_channels WHERE owner_id=$1", OWNER) == "Сохранённый снимок"
    print("OK: exact scope, 12 parallel clicks → one probe, applied cooldown, divergence, no Telegram writes, stale observation discarded")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with postgres(args.pg_bin) as fixture_dsn:
        asyncio.run(run(fixture_dsn))
