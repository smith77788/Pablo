"""Signed archive search against local disposable PostgreSQL; no Telegram calls."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
from time import perf_counter

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, percentile, postgres

OWNER, OTHER = 7201, 7202
TOKEN = "1:synthetic-archive"
ROWS = 32_000
TERM = "синтетический-маркер"


class SearchGate:
    """Pause the first read chunk once, without replacing any database query."""

    def __init__(self, pool):
        self.pool = pool
        self.armed = False
        self.inside = asyncio.Event()
        self.resume = asyncio.Event()

    async def checkpoint(self):
        if self.armed:
            self.armed = False
            self.inside.set()
            await asyncio.wait_for(self.resume.wait(), timeout=5)

    async def fetch(self, sql, *args):
        rows = await self.pool.fetch(sql, *args)
        await self.checkpoint()
        return rows

    async def fetchval(self, sql, *args):
        return await self.pool.fetchval(sql, *args)

    @asynccontextmanager
    async def acquire(self):
        gate = self
        async with self.pool.acquire() as conn:
            class Reader:
                fetchval = conn.fetchval
                transaction = conn.transaction

                async def cursor(self, sql, *args, **opts):
                    async for row in conn.cursor(sql, *args, **opts):
                        await gate.checkpoint()
                        yield row

            yield Reader()


async def run(dsn: str, baseline: bool) -> None:
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture",
                      TOKEN_ENCRYPTION_KEY="synthetic-archive-fixture", TOKEN_ENCRYPTION_KEYS_PREVIOUS="")
    from services import mini_app_vault
    from services.mini_app_auth import make_token
    from services.token_vault import encrypt_token

    async with asyncpg.create_pool(dsn, min_size=4, max_size=6) as pool:
        await pool.execute((ROOT / "schema_v163.sql").read_text())
        marker = encrypt_token("Документ " + TERM)
        other_ciphertext = encrypt_token("История синтетического чата")
        assert marker.startswith("ENC:")
        await pool.execute("""
            INSERT INTO vault_messages(owner_id,chat_id,msg_id,text_enc,msg_date,peer_name)
            SELECT $1, 701, n, CASE WHEN n IN (2001,$2) THEN $3 WHEN n%10=0 THEN $4
                                      ELSE 'История синтетического чата' END,
                   now()-make_interval(secs=>n), 'Синтетический клиент'
            FROM generate_series(1,$2) AS n
        """, OWNER, ROWS, marker, other_ciphertext)
        await pool.execute("""
            INSERT INTO vault_messages(owner_id,chat_id,msg_id,text_enc,msg_date)
            VALUES ($1,701,2001,$2,now())
        """, OTHER, marker)
        await pool.execute("ANALYZE vault_messages")
        gate = SearchGate(pool)
        app = web.Application()
        mini_app_vault.setup_routes(app, gate)
        async with TestClient(TestServer(app)) as client:
            async def search(uid=OWNER, *, authorized_owner=None, status=200):
                params = {"q": TERM}
                if authorized_owner:
                    params["owner_id"] = str(authorized_owner)
                headers = {"Authorization": "Bearer " + make_token(uid, TOKEN)} if uid else {}
                async with client.get("/api/miniapp/vault/search", params=params, headers=headers) as res:
                    assert res.status == status, (res.status, await res.text())
                    return await res.json()

            await search(None, status=401)
            await search(OTHER, authorized_owner=OWNER, status=403)
            own_other = await search(OTHER)
            assert own_other["archive_total"] == 1 and len(own_other["results"]) == 1

            gate.armed = True
            pending = asyncio.create_task(search())
            try:
                await asyncio.wait_for(gate.inside.wait(), timeout=5)
                async with pool.acquire() as writer:
                    async with writer.transaction():
                        await writer.execute("DELETE FROM vault_messages WHERE owner_id=$1 AND msg_id=1", OWNER)
                        await writer.execute("""
                            INSERT INTO vault_messages(owner_id,chat_id,msg_id,text_enc,msg_date)
                            VALUES($1,701,40000,'Запись для проверки',now()-interval '2 days')
                        """, OWNER)
            finally:
                gate.resume.set()
            sample = await pending
            assert sample["complete"] and sample["scanned"] == sample["archive_total"] == ROWS
            expected = [ROWS] if baseline else [2001, ROWS]
            assert [r["msg_id"] for r in sample["results"]] == expected
            assert all(r["text"] == "Документ " + TERM for r in sample["results"])
            print(f"Concurrent prune/insert: {len(expected)} of 2 matching records; complete=true")

            timings = []
            for _ in range(20):
                start = perf_counter()
                fresh = await search()
                timings.append((perf_counter() - start) * 1000)
                assert [r["msg_id"] for r in fresh["results"]] == [2001, ROWS]
                assert fresh["scanned"] == ROWS and fresh["complete"]
            print(f"Archive search HTTP p95={percentile(timings, .95):.2f} ms "
                  f"(20 warmed requests, {ROWS:,} rows, same two matches)")

            if not baseline:
                async with asyncio.timeout(15):
                    parallel = await asyncio.gather(*(search() for _ in range(8)))
                assert all([r["msg_id"] for r in result["results"]] == [2001, ROWS] for result in parallel)
                assert pool.get_idle_size() == pool.get_size()
                assert await pool.fetchval("SELECT 1") == 1
                print("8/8 parallel searches on a six-connection pool; all connections returned")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--observe-baseline", action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn, args.observe_baseline))
