"""Signed preview, confirmation, lost-response recovery and load on disposable PG."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from statistics import median
import time

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import postgres

AUTH = "1:synthetic-local-fleet-check"
PATH = "/api/miniapp/accounts/mass"
BASE = {"op": "set_pool", "value": "target", "select_all_filtered": True, "q": "fleet"}


async def run(dsn, baseline):
    os.environ.update(DATABASE_URL=dsn, BOT_TOKEN=AUTH, MANAGER_BOT_TOKEN=AUTH,
                      PYTHON_DOTENV_DISABLED="1", TG_API_ID="1", TG_API_HASH="fixture")
    from services.mini_app_accounts import setup_routes
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=2, max_size=8) as pool:
        await pool.execute("""
            CREATE TABLE tg_accounts(
                id bigint PRIMARY KEY, owner_id bigint NOT NULL, pool text,
                phone text, first_name text, username text
            );
            CREATE INDEX ON tg_accounts(owner_id, id);
            CREATE TABLE operation_audit(
                owner_id bigint, action text, target text, result text,
                error_msg text, operation_id bigint, occurred_at timestamptz DEFAULT now()
            );
            CREATE INDEX ON operation_audit(owner_id, occurred_at DESC);
            INSERT INTO tg_accounts
              SELECT i, 38, CASE WHEN i%5=0 THEN 'old' ELSE 'target' END, NULL, 'fleet', NULL
              FROM generate_series(1,10000) i;
            INSERT INTO tg_accounts VALUES (20001,39,'other',NULL,'fleet',NULL);
        """)
        app = web.Application()
        setup_routes(app, pool)

        async with TestClient(TestServer(app)) as client:
            async def post(body, owner=38):
                headers = {"Authorization": "Bearer " + make_token(owner, AUTH)}
                async with client.post(PATH, json=body, headers=headers) as r:
                    return r.status, await r.json()

            async def prep(body=BASE):
                status, p = await post({**body, "pool_plan": "preview"})
                assert status == 200, p
                return {**body, "pool_plan": "apply", "confirmation": p["confirmation"]}, p

            async def fixtures():
                await pool.execute("""
                    UPDATE tg_accounts SET pool=CASE WHEN id%5=0 THEN 'old' ELSE 'target' END
                    WHERE owner_id=38 AND (pool='target') IS DISTINCT FROM (id%5<>0)
                """)

            if not baseline:
                plan, before = await prep()
                assert before["count"] == 2000 and before["unchanged"] == 8000
                assert await pool.fetchval("SELECT COUNT(*) FROM operation_audit") == 0
                assert (await post(plan, owner=39))[0] == 409
                assert (await post({**plan, "value": "wrong"}))[0] == 409
                assert (await post({**plan, "scope": "platform"}))[0] == 400
                await pool.execute("INSERT INTO tg_accounts VALUES(20002,38,'old',NULL,'fleet',NULL)")
                assert (await post(plan))[0] == 409
                assert await pool.fetchval("SELECT COUNT(*) FROM tg_accounts WHERE pool='target'") == 8000
                await pool.execute("DELETE FROM tg_accounts WHERE id=20002")
                await pool.execute("UPDATE tg_accounts SET pool='changed by another operator' WHERE id=5")
                assert (await post(plan))[0] == 409
                await pool.execute("UPDATE tg_accounts SET pool='old' WHERE id=5")
                # Fault in the durable audit write must roll back changed rows.
                await pool.execute("ALTER TABLE operation_audit ADD CONSTRAINT synthetic_fail CHECK (action<>'pool_assign')")
                assert (await post(plan))[0] == 500
                assert await pool.fetchval("SELECT COUNT(*) FROM tg_accounts WHERE pool='target'") == 8000
                await pool.execute("ALTER TABLE operation_audit DROP CONSTRAINT synthetic_fail")
                replies = await asyncio.gather(*(post(plan) for _ in range(16)))
                assert all(status == 200 and r["count"] == 2000 for status, r in replies)
                assert sum(not row["replayed"] for _, row in replies) == 1
                assert await pool.fetchval("SELECT COUNT(*) FROM operation_audit") == 1
                assert await pool.fetchval("SELECT COUNT(*) FROM tg_accounts WHERE pool='target'") == 10000
                # Replay after a fresh human change must not move the row back.
                await pool.execute("UPDATE tg_accounts SET pool='other operator' WHERE id=5")
                assert (await post(plan))[1]["replayed"]
                assert await pool.fetchval("SELECT pool FROM tg_accounts WHERE id=5") == "other operator"
                assert await pool.fetchval("SELECT pool FROM tg_accounts WHERE id=20001") == "other"
                explicit, p = await prep({"op": "set_pool", "value": "", "account_ids": [1,1,20001,20003]})
                assert p["count"] == 1 and p["unavailable"] == 2
                assert (await post(explicit))[0] == 200
                assert await pool.fetchval("SELECT pool IS NULL FROM tg_accounts WHERE id=1")
                _, p = await prep({"op": "set_pool", "value": "", "account_ids": [1]})
                assert p["count"] == 0 and p["unchanged"] == 1
                from services import mini_app_accounts as routes
                old_cap = routes.MASS_CAP
                try:
                    routes.MASS_CAP = 3
                    assert (await post({**BASE,"pool_plan":"preview"}))[0] == 422
                finally:
                    routes.MASS_CAP = old_cap
            else:
                # The old path resolves the live filter again with no approved baseline.
                await pool.execute("INSERT INTO tg_accounts VALUES(20002,38,'old',NULL,'fleet',NULL)")
                st, r = await post(BASE)
                assert st == 200 and r["count"] == 2001
                assert await pool.fetchval("SELECT pool FROM tg_accounts WHERE id=20002") == "target"
                await pool.execute("DELETE FROM tg_accounts WHERE id=20002")

            writes, previews, replays = [], [], []
            for i in range(13):
                await fixtures()
                start = time.perf_counter()
                body = BASE if baseline else (await prep())[0]
                preview = (time.perf_counter()-start)*1000
                start = time.perf_counter()
                status, result = await post(body)
                write = (time.perf_counter()-start)*1000
                assert status == 200 and result["count"] == 2000
                start = time.perf_counter()
                status, repeated = await post(body)
                replay = (time.perf_counter()-start)*1000
                assert status == 200 and repeated["count"] == (0 if baseline else 2000)
                if i >= 3:
                    writes.append(write)
                    previews.append(preview)
                    replays.append(replay)
            print(json.dumps({
                "baseline":baseline, "rows":10000, "changed":2000,
                "preview_p50_ms":round(median(previews),2),
                "apply_p50_ms":round(median(writes),2),
                "replay_p50_ms":round(median(replays),2),
                "new_target_moves_after_approval":1 if baseline else 0
            }))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pg-bin", type=Path, required=True)
    p.add_argument("--baseline", action="store_true")
    args = p.parse_args()
    with postgres(args.pg_bin.resolve()) as dsn:
        asyncio.run(run(dsn, args.baseline))
