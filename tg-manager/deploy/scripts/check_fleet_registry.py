"""Exercise authenticated fleet registry against disposable PostgreSQL and synthetic data."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import statistics
from unittest.mock import patch

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from check_crm_read_path import ROOT, CountedPool, measure, postgres

ROUTE = "/api/miniapp/fleet/registry"
OWNER = 301
OTHER = 302
SEED_SQL = """
ALTER TABLE managed_channels ADD COLUMN type TEXT;
ALTER TABLE managed_channels ADD COLUMN is_admin BOOLEAN, ADD COLUMN is_creator BOOLEAN;
ALTER TABLE managed_bots ADD COLUMN deleted_at TIMESTAMPTZ;
INSERT INTO tg_accounts(id,owner_id,phone,session_str,first_name,username,is_active)
 SELECT i,301,i::text,'session-never-export','Account '||i,'account'||i,i<>2
 FROM generate_series(1,1000) i;
INSERT INTO tg_accounts(id,owner_id,phone,session_str,first_name)
 VALUES (1001,302,'other','other-session','Foreign account');
INSERT INTO managed_bots(bot_id,token,first_name,added_by)
 SELECT 9007199254740992+i,'token-never-export-'||i,'Bot '||i,301
 FROM generate_series(1,1000) i;
INSERT INTO managed_bots(bot_id,token,first_name,added_by,deleted_at)
 VALUES (1,'deleted','Deleted bot',301,now()), (2,'foreign','Foreign bot',302,NULL);
INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type)
 SELECT 301,CASE i WHEN 1 THEN 1001 WHEN 2 THEN 2 ELSE 1 END,
        i, CASE i WHEN 1 THEN 'Контроль % _' ELSE 'Resource '||i END,
        CASE WHEN i=4 THEN NULL WHEN i%2=0 THEN 'supergroup' ELSE 'channel' END
 FROM generate_series(1,2000) i;
INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type)
 VALUES (302,1001,1,'Foreign channel','channel');
UPDATE managed_channels SET is_admin=true,is_creator=true WHERE channel_id IN (1,3);
UPDATE managed_channels SET is_admin=true,is_creator=false WHERE owner_id=301 AND channel_id=5;
UPDATE managed_channels SET is_admin=false,is_creator=false WHERE owner_id=301 AND channel_id=6;
UPDATE managed_channels SET is_admin=false,is_creator=true WHERE owner_id=301 AND channel_id=7;
INSERT INTO ecosystems(id, owner_id, name)
 VALUES (10,301,'Own ecosystem'),(11,302,'Foreign ecosystem'),(12,301,'Foreign membership');
INSERT INTO ecosystem_members(ecosystem_id,owner_id,object_type,object_id)
 VALUES (10,301,'channel',3),(11,301,'channel',3),(12,302,'channel',3);

"""


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-fleet-registry",
                       "MANAGER_BOT_TOKEN": "1:synthetic-fleet-registry",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import fleet_registry, mini_app_fleet, mini_app_saved_views
    from services.mini_app_auth import make_token

    def auth(uid):
        return {"Authorization": "Bearer " + make_token(uid, os.environ["BOT_TOKEN"])}

    owner = auth(OWNER)
    async with asyncpg.create_pool(dsn, min_size=2, max_size=12) as pool:
        await pool.execute("""CREATE TABLE managed_bots (
            bot_id bigint PRIMARY KEY, token text, first_name text, username text,
            added_by bigint NOT NULL, is_active boolean NOT NULL DEFAULT true
        )""")
        for name in ("schema_v15.sql", "schema_v19.sql", "schema_v67.sql", "schema_v314_fleet_tags_views.sql"):
            await pool.execute((ROOT / name).read_text())
        await pool.execute(SEED_SQL)
        counted = CountedPool(pool)
        app = web.Application()
        mini_app_fleet.setup_routes(app, counted)
        mini_app_saved_views.setup_routes(app, counted)
        async with TestClient(TestServer(app)) as client:
            async def get(suffix, headers=owner, want=200):
                async with client.get(ROUTE + suffix, headers=headers) as response:
                    assert response.status == want, (response.status, await response.text())
                    return await response.json()

            await get("", headers={}, want=401)
            await get("?kind=invalid", want=400)
            await get("?role=invalid", want=400)
            await get("?offset=-1", want=400)
            first = await get("")
            assert first["counts"] == {"all": 4000, "account": 1000, "bot": 1000,
                                       "channel": 1000, "group": 999, "unknown": 1, "attention": 4}
            assert len(first["items"]) == 50 and first["has_more"] and first["total"] == 4000
            channel = await get("?q=channel%3A3")
            assert channel["total"] == 1
            assert channel["items"][0]["ecosystems"] == [{"id": "10", "name": "Own ecosystem"}]
            await pool.execute("UPDATE managed_channels SET username='changed' WHERE owner_id=301 AND channel_id=3")
            assert (await get("?q=channel%3A3"))["items"][0]["username"] == "changed"
            assert (await get("?q=account%3A1"))["items"][0]["kind"] == "account"
            assert first["coverage"] == {"unknown_role": 1997, "broken_link": 2}
            view_url = "/api/miniapp/views"
            async with client.post(view_url, headers=owner, json={
                "kind": "registry", "name": "Fixture filter", "params": {"kind": "channel", "q": "x"*120},
            }) as response:
                assert response.status == 200, await response.text()
                assert (await response.json())["params"]["q"] == "x"*120
            for who, expected in ((owner, 1), (auth(OTHER), 0)):
                async with client.get(view_url+"?kind=registry", headers=who) as response:
                    assert response.status == 200 and len((await response.json())["views"]) == expected

            raw = json.dumps(first, ensure_ascii=False)
            assert all(x not in raw for x in ("Foreign", "session-never-export", "token-never-export", "Deleted bot"))
            attention = await get("?attention=1")
            assert attention["total"] == 4
            assert {r["state"] for r in attention["items"]} == {
                "disabled", "missing_account", "disabled_account", "unknown"}
            missing = next(r for r in attention["items"] if r["state"] == "missing_account")
            assert missing["account_id"] is None and missing["account_title"] is None
            assert missing["recorded_role"] == "unknown"
            assert [r["id"] for r in (await get("?role=owner"))["items"]] == ["3"]
            assert [r["id"] for r in (await get("?role=admin"))["items"]] == ["5"]
            assert [r["id"] for r in (await get("?role=member&kind=group"))["items"]] == ["6"]
            assert (await get("?role=unknown&q=Resource+7"))["items"][0]["recorded_role"] == "unknown"
            assert (await get("?role=unknown&kind=account"))["total"] == 0
            assert (await get("?role=owner", headers=auth(OTHER)))["total"] == 1

            assert (await get("?q=%25%20_"))["total"] == 1
            assert (await get("?q=%40account1000&kind=account"))["total"] == 1
            assert (await get("?kind=group&offset=999"))["total"] == 999
            assert (await get("?kind=group&offset=999"))["items"] == []
            assert (await get("", headers=auth(OTHER)))["total"] == 3
            page = await get("?kind=bot")
            more = await get("?kind=bot&offset=50")
            assert int(page["items"][0]["id"]) > 2**53
            assert not {r["id"] for r in page["items"]} & {r["id"] for r in more["items"]}
            results = await measure(client, [ROUTE, ROUTE+"?q=Resource+1",
                                             ROUTE+"?attention=1"], owner, counted)
            assert results["sql_per_request"] == 1
            print(json.dumps({"owner_resources": 4000, "other_owner_resources": 3,
                              "requests": 144, "concurrency": 24, **results}))


            # Keep the original mixed-read baseline above. Compare the exact-ID
            # branch against the same signed HTTP route with fast matching off.
            await pool.execute("""
                INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type)
                VALUES (301,1,-9223372036854775808,'Minimum ID','channel'),
                       (301,1,9223372036854775807,'Maximum ID','supergroup'),
                       (301,1,0,'Zero ID','new_type');
            """)
            typed = [
                "?q=channel%3A3", "?q=group%3A6", "?q=account%3A1",
                "?q=bot%3A9007199254740993", "?q=channel%3A999999",
            ]
            extra = [
                "?q=channel%3A1",  # Same channel ID in both owners.
                "?q=channel%3A2", "?q=group%3A2&attention=1",
                "?q=BoT%3A9007199254740993&kind=bot",
                "?q=account%3A1001", "?q=bot%3A1",  # Other owner, deleted bot.
                "?q=group%3A6&role=member", "?q=channel%3A3&role=admin",
                "?q=channel%3A3&offset=50", "?q=channel%3A3&kind=bot",
                "?q=unknown%3A0", "?q=unknown%3A-0", "?q=channel%3A03",
                "?q=channel%3A-9223372036854775808", "?q=group%3A9223372036854775807",
                "?q=channel%3A9223372036854775808", "?q=channel%3A-9223372036854775809",
                "?q=channel%3A%2B3", "?q=channel%3A３", "?q=Resource+1",
            ]

            async def snapshots():
                return [
                    await get(suffix, headers=who)
                    for who in (owner, auth(OTHER)) for suffix in typed + extra
                ]

            assert fleet_registry._typed_id("unknown:0") == 0
            assert fleet_registry._typed_id("CHANNEL:-9223372036854775808") == -(2**63)
            assert fleet_registry._typed_id("channel:9223372036854775808") is None
            assert fleet_registry._typed_id("channel:03") is None
            with patch.object(fleet_registry, "_typed_id", new=lambda _query: None):
                baseline = await snapshots()
            assert baseline == await snapshots()

            batches = {"baseline": [], "optimized": []}
            paths = [ROUTE + suffix for suffix in typed]
            # Reverse which query variant goes first across warm batches.
            for optimized in (False, True, True, False, False, True):
                if optimized:
                    metrics = await measure(client, paths, owner, counted)
                else:
                    with patch.object(fleet_registry, "_typed_id", new=lambda _query: None):
                        metrics = await measure(client, paths, owner, counted)
                assert metrics["sql_per_request"] == 1
                batches["optimized" if optimized else "baseline"].append(metrics)
            print(json.dumps({
                "exact_id_lookup": {
                    variant: {
                        metric: statistics.median(run[metric] for run in runs)
                        for metric in runs[0]
                    }
                    for variant, runs in batches.items()
                },
                "owner_resources": 4003,
                "comparison_cases": len(baseline),
                "requests_per_batch": 144,
                "batches_per_variant": 3,
                "concurrency": 24,
            }))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with postgres(args.pg_bin) as fixture_dsn:
        asyncio.run(run(fixture_dsn))
