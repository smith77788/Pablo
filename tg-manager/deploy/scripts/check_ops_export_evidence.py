"""Compare CSV/JSON operation-history evidence through signed local HTTP."""
from __future__ import annotations

import argparse
import asyncio
import csv
import io
import os
from pathlib import Path
from time import perf_counter

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, percentile, postgres

TOKEN = "1:synthetic-export-proof"
OWNER, OTHER, LARGE = 11441, 11442, 11443
PATH = "/api/miniapp/operations/export"
CAP = 50_000


class CountReadBoundary:
    """Insert a fixture after fetching export rows, to separate inconsistent reads."""

    def __init__(self, pool):
        self.pool = pool
        self.inject = False

    def __getattr__(self, key):
        return getattr(self.pool, key)

    async def fetch(self, sql, *args):
        rows = await self.pool.fetch(sql, *args)
        if self.inject and "FROM operation_queue" in sql:
            self.inject = False
            await self.pool.execute(
                "INSERT INTO operation_queue(owner_id,op_type,label) VALUES($1,'account_scan','later synthetic record')",
                OWNER,
            )
        return rows


def decode_csv(payload):
    raw = payload.decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(raw)))


async def run(dsn: str, baseline: bool) -> None:
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import mini_app_operations
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=2, max_size=5) as pool:
        await pool.execute((ROOT / "schema_v27.sql").read_text())
        await pool.execute((ROOT / "schema_v156.sql").read_text())
        await pool.execute("""
            ALTER TABLE operation_queue ADD COLUMN label text;
            ALTER TABLE operation_queue ADD COLUMN retry_count int DEFAULT 0;
            INSERT INTO network_instances (id, owner_id, name) VALUES
                (210,11441,'Owner synthetic'), (211,11442,'Other synthetic');
            INSERT INTO operation_queue (owner_id,op_type,label,status,params,retry_count) VALUES
                (11441,'account_scan','=synthetic label','partial','{"project_id":210}',0),
                (11441,'account_scan','Recovered','done','{"project_id":210}',3),
                (11441,'account_scan','Outside project','done','{}',0),
                (11442,'account_scan','Foreign','done','{"project_id":210}',4);
            INSERT INTO operation_log (op_id,step_num,target,status)
                VALUES (1,1,'resource A','error'), (1,2,'resource B','error'),
                       (1,3,'promote','error'), (1,4,'resource C','ok'), (4,1,'foreign','error');
        """)
        proxy = CountReadBoundary(pool)
        app = web.Application()
        mini_app_operations.setup_routes(app, proxy)

        async with TestClient(TestServer(app)) as client:
            async def get(query="", uid=OWNER, status=200):
                auth = {"Authorization": "Bearer " + make_token(uid, TOKEN)} if uid else {}
                async with client.get(PATH + query, headers=auth) as response:
                    assert response.status == status, (response.status, await response.read())
                    return await response.json() if "json" in query and status == 200 else await response.read()

            project = await get("?project_id=210&format=json")
            partial, recovered = sorted(project["operations"], key=lambda r: r["id"])
            assert len(project["operations"]) == project["total"] == 2
            assert (partial["err_cnt"], recovered["err_cnt"]) == ((0,3) if baseline else (2,0))
            if not baseline:
                assert (partial["retry_count"], recovered["retry_count"]) == (0,3)
            csv_project = decode_csv(await get("?project_id=210"))
            assert len(csv_project) == 2 and all(r["Метка"] != "Foreign" for r in csv_project)
            assert csv_project[-1]["Метка"].startswith("'=")
            if not baseline:
                assert [(r["Ошибок целей"], r["Повторов запуска"]) for r in csv_project] == [
                    ("0", "3"), ("2", "0"),
                ]
            await get("?project_id=210&format=json", uid=OTHER, status=404)
            await get("?format=json", uid=None, status=401)
            assert (await get("?format=json", uid=8101))["total"] == 0

            proxy.inject = True
            boundary = await get("?format=json")
            assert len(boundary["operations"]) == 3
            assert boundary["total"] == (4 if baseline else 3)
            assert (await get("?format=json"))["total"] == 4
            print(f"Errors with no retries={partial['err_cnt']}; errors after recovery={recovered['err_cnt']}; "
                  f"snapshot returned {len(boundary['operations'])} of {boundary['total']}")

            await pool.execute("""
                INSERT INTO operation_queue(owner_id,op_type,label,created_at)
                SELECT $1,'account_scan','fixture '||i,
                       CASE WHEN i=1 THEN now()-interval '1 day' ELSE now() END
                FROM generate_series(1,$2::int) i
            """, LARGE, CAP)
            fixed_limit = await get("?format=json", uid=LARGE)
            assert fixed_limit["total"] == len(fixed_limit["operations"]) == CAP
            assert fixed_limit["truncated"] is baseline
            ids = [r["id"] for r in fixed_limit["operations"]]
            assert ids == sorted(ids, reverse=True)
            await pool.execute("""
                INSERT INTO operation_queue(owner_id,op_type,label) VALUES($1,'account_scan','latest')
            """, LARGE)
            limited = decode_csv(await get(uid=LARGE))
            assert len(limited) == CAP + (not baseline)
            assert "fixture 1" not in {r["Метка"] for r in limited}
            assert any("Выгрузка неполная" in r["Метка"] for r in limited[-1:]) is (not baseline)
            print(f"At exactly 50,000: truncated={fixed_limit['truncated']}; "
                  f"at 50,001: CSV {'has notice' if not baseline else 'silently truncated'}")
            readings = await asyncio.gather(*(get("?format=json", uid=OWNER if i % 2 else OTHER)
                                               for i in range(16)))
            assert all(all(r["label"] != "Foreign" for r in d["operations"]) if i % 2
                       else [r["label"] for r in d["operations"]] == ["Foreign"]
                       for i,d in enumerate(readings))

            # Same workload per revision; write only fixture rows, dispatch nothing.
            bench = 11444
            await pool.execute("""
                WITH inserted AS (
                    INSERT INTO operation_queue(owner_id,op_type,label,total_items,done_items)
                    SELECT $1,'account_scan','observed fixture',3,2 FROM generate_series(1,5000)
                    RETURNING id
                )
                INSERT INTO operation_log(op_id,step_num,target,status)
                SELECT id,n,'resource ' || n, CASE WHEN n=2 THEN 'error' ELSE 'ok' END
                FROM inserted CROSS JOIN generate_series(1,3) n
            """, bench)
            await pool.execute("ANALYZE operation_queue; ANALYZE operation_log;")
            for query in ("", "?format=json"):
                for _ in range(3):
                    await get(query, uid=bench)
                elapsed = []
                for _ in range(25):
                    t0 = perf_counter()
                    await get(query, uid=bench)
                    elapsed.append((perf_counter()-t0)*1000)
                print(f"{query or 'CSV'}: 5,000 operations / 15,000 log rows; p95 {percentile(elapsed,.95):.2f} ms (25 warmed requests)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--observe-baseline", action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn, args.observe_baseline))
