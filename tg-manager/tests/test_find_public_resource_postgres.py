"""Public link to the actual owned resource, on signed HTTP and isolated PG."""
from __future__ import annotations

import asyncio
import os

import pytest

from services import mini_app_global_search as search

DSN = os.getenv("INFRAGRAM_TEST_DSN")
OWNER, FOREIGN = 99282561, 99282562
CHANNEL = -9007199254741011
BOT = 9007199254741013
PATH = "/api/miniapp/search/everything"


@pytest.mark.parametrize(("raw", "expected"), [
    ("@REGION_Desk", (True, "region_desk")),
    ("HTTPS://T.ME/Region_Desk/732/9?single#x", (True, "region_desk")),
    ("telegram.me/s/Region_Desk/73/", (True, "region_desk")),
    ("t.me/+InviteCode", (True, "")),
    ("t.me/c/125619/88", (True, "")),
    ("t.me/joinchat", (True, "")),
    ("t.me/region_desk/admin", (True, "")),
    ("https://t.me.invalid/region_desk", (False, "")),
    ("https://t.me@invalid/region_desk", (False, "")),
    ("регион", (False, "")),
])
def test_only_known_public_addresses(raw, expected):
    assert search.resource_address(raw) == expected


@pytest.mark.skipif(not DSN, reason="нужен тестовый PostgreSQL")
def test_one_paste_jumps_to_correct_card_not_similar_or_foreign(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import asyncpg

    from services import mini_app_channels
    from services.mini_app_auth import make_token

    secret = "123456:find-resource-fixture"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setenv("MANAGER_BOT_TOKEN", secret)

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=4) as pool:
            account = await pool.fetchval(
                """INSERT INTO tg_accounts(owner_id,phone,session_str,username)
                   VALUES($1,'fixture:find-resource','fixture','MyRegionAcct') RETURNING id""", OWNER)
            foreign_account = await pool.fetchval(
                """INSERT INTO tg_accounts(owner_id,phone,session_str)
                   VALUES($1,'fixture:find-foreign','fixture') RETURNING id""", FOREIGN)
            await pool.execute(
                """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,username,members_count)
                   VALUES($1,$2,$3,'Редакция региона','channel','Region_Desk',0),
                         ($4,$5,$3-20,'Чужой канал','channel','Region_Desk',0)""",
                OWNER, account, CHANNEL, FOREIGN, foreign_account)
            await pool.execute(
                """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,username,members_count)
                   SELECT $1,$2,(-1000000000000-tax),'Регион '||tax,'channel',
                          'region_desk_'||tax,1000+tax FROM generate_series(1,1000) AS tax""", OWNER, account)
            await pool.execute(
                """INSERT INTO managed_bots(token,bot_id,username,first_name,added_by,extra_username,extra_username_verified)
                   VALUES('1:fixtureA',$1,'primary_bot','Готовый бот',$2,'Verified_Deskbot',true),
                         ('1:fixtureB',$1+1,'other_primary_bot','Чужой бот',$3,'Private_Otherbot',true),
                         ('1:fixtureC',$1+2,'third_primary_bot','Без проверки',$2,'Unknown_Deskbot',false),
                         ('1:fixtureD',$1+3,'removed_deskbot','Удалённый',$2,null,false),
                         ('1:fixtureE',$1+4,'region_desk_bot','Похожий бот',$2,null,false)""",
                BOT, OWNER, FOREIGN)
            await pool.execute("UPDATE managed_bots SET deleted_at=now() WHERE bot_id=$1", BOT + 3)
            app = web.Application()
            search.setup_routes(app, pool)
            mini_app_channels.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as c:
                def auth(uid):
                    return {"Authorization": "Bearer " + make_token(uid, secret)}
                async def lookup(q, uid=OWNER):
                    resp = await c.get(PATH, params={"q": q}, headers=auth(uid))
                    assert resp.status == 200
                    assert resp.headers["Cache-Control"] == "private, no-store"
                    return await resp.json()

                denied = await c.get(PATH, params={"q": "t.me/Region_Desk"})
                assert denied.status == 401
                original = await lookup("https://t.me/REGION_Desk/732?single#ignored")
                assert original["direct"] and original["q"] == "@region_desk"
                assert not original["failed"] and original["found"] == 1, original
                hit = original["groups"][0]["items"][0]
                assert hit == {"title":"Редакция региона","subtitle":"@Region_Desk",
                               "fn":"openChannel","arg":str(CHANNEL)}
                assert (await lookup("Редакция региона"))["groups"][0]["items"][0]["arg"] == str(CHANNEL)
                detail = "/api/miniapp/channel/" + hit["arg"]
                shown = await c.get(detail, headers=auth(OWNER))
                assert shown.status == 200 and (await shown.json())["channel"]["title"] == hit["title"]
                assert (await c.get(detail, headers=auth(FOREIGN))).status == 404
                alias = await lookup("t.me/verified_deskBOT?start=123")
                assert alias["found"] == 1 and alias["groups"][0]["items"][0]["arg"] == str(BOT)
                account_hit = await lookup("@myregionacct")
                assert account_hit["found"] == 1 and account_hit["groups"][0]["items"][0]["arg"] == str(account)
                for query in ("@removed_deskbot", "@unknown_deskbot", "t.me/private_otherbot",
                              "t.me/c/125619/88", "t.me/+private"):
                    empty = await lookup(query)
                    assert empty["found"] == 0 and empty["failed"] == [], empty

    asyncio.run(scenario())
