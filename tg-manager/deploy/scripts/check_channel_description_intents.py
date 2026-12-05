"""Exercise local staged configuration in disposable PostgreSQL; never call Telegram."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
from uuid import UUID

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from check_crm_read_path import ROOT, postgres

OWNER, OTHER = 301, 302
PATH = "/api/miniapp/channels/description_plan"


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-description", "MANAGER_BOT_TOKEN": "1:synthetic-description",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import mini_app_channels
    from services.mini_app_auth import make_token

    def auth(user):
        return {"Authorization": "Bearer " + make_token(user, os.environ["BOT_TOKEN"])}

    async with asyncpg.create_pool(dsn, min_size=2, max_size=12) as pool:
        await pool.execute("CREATE TABLE platform_users(user_id bigint PRIMARY KEY)")
        await pool.execute("INSERT INTO platform_users VALUES (301),(302)")
        for name in ("schema_v15.sql", "schema_v19.sql", "schema_v48.sql",
                     "schema_v193_channel_ownership.sql", "schema_v408_channel_description_intents.sql"):
            await pool.execute((ROOT / name).read_text())
        await pool.execute("""
            ALTER TABLE managed_channels ADD COLUMN about text;
            INSERT INTO tg_accounts(id,owner_id,phone,session_str) VALUES (1,301,'a','fixture'),(2,302,'b','fixture');
            INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,is_admin,is_creator,about) VALUES
              (301,1,101,'Пробный','channel',true,true,'Старое'),
              (301,1,102,'Второй','channel',true,true,NULL),
              (301,1,103,'Третий','channel',true,true,'Третье'),
              (301,1,104,'Роль не подтверждена','channel',true,false,'Не менять'),
              (302,2,105,'Данные другого владельца','channel',true,true,'Чужое');
        """)
        app = web.Application()
        mini_app_channels.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def post(url, body, status=200, who=OWNER):
                async with client.post(url, headers=auth(who) if who else {}, json=body) as res:
                    assert res.status == status, (res.status, await res.text())
                    return await res.json()

            async def stage(key, step, status=200, who=OWNER):
                return await post(PATH + "/" + key + "/save", {"stage": step}, status, who)

            wanted = {"channel_ids": ["102", "101", "103", "104", "105", "106"], "value": "Новый стандарт"}
            await post(PATH, wanted, 401, who=None)
            await post(PATH, {**wanted, "channel_ids": [101]}, 400)
            a = await post(PATH, wanted)
            assert a["canary_id"] == "101"
            assert a["totals"] == {"requested": 6, "candidate": 3, "manual_check": 1, "unavailable": 2}
            assert [i["title"] for i in a["items"][-2:]] == [None,None]
            assert not a["telegram_verified"] and a["mode"] == "preview"
            assert not await pool.fetchval("SELECT 1 FROM channel_description_intents")
            await stage(a["plan_id"], "remaining", 409)
            await stage(a["plan_id"], "canary", 404, who=OTHER)
            retries = await asyncio.gather(*(stage(a["plan_id"], "canary") for _ in range(12)))
            assert sum(x["replayed"] for x in retries) == 11
            assert all(x["saved"] == 1 and not x["telegram_changed"] for x in retries)
            # Change one member through another approved plan. The older remainder
            # must fail as one batch, leaving the third object untouched.
            b = await post(PATH, {"channel_ids": ["102"], "value": ""})
            assert (await stage(b["plan_id"], "canary"))["saved"] == 1
            await stage(a["plan_id"], "remaining", 409)
            assert not await pool.fetchval("SELECT 1 FROM channel_description_intents WHERE channel_id=103")
            assert await pool.fetchval("SELECT desired FROM channel_description_intents WHERE channel_id=102") == ""

            c = await post(PATH, {"channel_ids": ["101", "103"], "value": "Исправленный стандарт"})
            assert (await stage(c["plan_id"], "canary"))["saved"] == 1
            assert (await stage(c["plan_id"], "remaining"))["saved"] == 1
            assert (await stage(c["plan_id"], "remaining"))["replayed"]
            # Same text saved by a newer review is still a different revision.
            original_canary = await post(PATH, {"channel_ids": ["101", "103"], "value": "Тест ревизии"})
            assert (await stage(original_canary["plan_id"], "canary"))["saved"] == 1
            newer_canary = await post(PATH, {"channel_ids": ["101"], "value": "Тест ревизии"})
            assert (await stage(newer_canary["plan_id"], "canary"))["saved"] == 1
            await stage(original_canary["plan_id"], "remaining", 409)
            assert await pool.fetchval("SELECT desired FROM channel_description_intents WHERE channel_id=103") == "Исправленный стандарт"
            d = await post(PATH, {"channel_ids": ["103"], "value": "Просроченная"} )
            await pool.execute("UPDATE channel_description_plans SET valid_until=now()-interval '1 hour' WHERE id=$1",
                               UUID(d["plan_id"]))
            await stage(d["plan_id"], "canary", 409)
            e = await post(PATH, {"channel_ids": ["103"], "value": "Роль отозвана"})
            await pool.execute("UPDATE managed_channels SET is_creator=false WHERE owner_id=$1 AND channel_id=103", OWNER)
            await stage(e["plan_id"], "canary", 409)
            assert await pool.fetchval("SELECT count(*) FROM channel_description_intents") == 3
            assert await pool.fetchval("SELECT about FROM managed_channels WHERE owner_id=$1 AND channel_id=101", OWNER) == "Старое"
            assert await pool.fetchval("SELECT about FROM managed_channels WHERE owner_id=$1 AND channel_id=105", OTHER) == "Чужое"
    print("OK: owner scope, exact preview, canary first, 12 repeats, stale batch rollback, expired plan, and no Telegram writes.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with postgres(args.pg_bin) as fixture_dsn:
        asyncio.run(run(fixture_dsn))
