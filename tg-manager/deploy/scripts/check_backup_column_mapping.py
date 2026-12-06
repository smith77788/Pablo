"""Exercise archive column mapping on a disposable PostgreSQL, never a live backup."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import time

import asyncpg

from check_crm_read_path import percentile, postgres
from services import db_backup


class Connection:
    def __init__(self, conn, counters):
        self.conn, self.counters = conn, counters

    def __getattr__(self, name):
        return getattr(self.conn, name)

    async def fetch(self, sql, *args):
        self.counters.append("fetch")
        return await self.conn.fetch(sql, *args)

    async def fetchval(self, sql, *args):
        if "to_regclass" in sql:
            self.counters.append("lookup")
        return await self.conn.fetchval(sql, *args)


class Observed:
    def __init__(self, pool):
        self.pool, self.lookups = pool, []

    def acquire(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def wrapped():
            async with self.pool.acquire() as conn:
                yield Connection(conn, self.lookups)
        return wrapped()


async def run(dsn, baseline):
    async with asyncpg.create_pool(dsn, min_size=2, max_size=3) as pool:
        await pool.execute('CREATE TABLE sample("given,name" text, family_name text)')
        await pool.execute('INSERT INTO sample VALUES ($1,$2),($3,$4)', "Ada", "Lovelace", "Grace", "Hopper")
        fixtures = tuple(f"fixture_{i}" for i in range(48))
        for table in fixtures:
            await pool.execute(f"CREATE TABLE {table}(id int PRIMARY KEY, value text)")
            await pool.execute(f"INSERT INTO {table} SELECT g, md5(g::text) FROM generate_series(1,60) g")
        archive = await db_backup.create_archive(pool, exclude=set())
        await pool.execute('DROP TABLE sample; CREATE TABLE sample(family_name text, "given,name" text)')
        observed = Observed(pool)
        samples = []
        for i in range(12):
            start = time.perf_counter_ns()
            drill = await db_backup.restore_drill(observed, archive)
            assert drill["ok"] and drill["tables"] == 49 and drill["rows"] == 2882
            if i > 1:
                samples.append((time.perf_counter_ns()-start)/1e6)
            if i == 1:
                observed.lookups.clear()
        metadata_reads = len(observed.lookups) / len(samples)
        assert await pool.fetchval("SELECT to_regnamespace('restore_drill_tmp')") is None
        assert await pool.fetchval("SELECT count(*) FROM sample") == 0
        restored = await db_backup.restore_archive(pool, archive)
        assert restored["rows"] == 2882
        rows = [tuple(r) for r in await pool.fetch('SELECT "given,name", family_name FROM sample ORDER BY 1')]
        correct = rows == [("Ada", "Lovelace"), ("Grace", "Hopper")]
        assert correct != baseline
        await pool.execute('ALTER TABLE sample RENAME COLUMN "given,name" TO alternate_name')
        renamed = await db_backup.restore_drill(pool, archive)
        assert renamed["ok"] == baseline
        if not baseline:
            assert renamed["mismatched"] == ["sample: состав столбцов отличается"]
            assert renamed["rows"] == 2880
            await pool.execute(f"INSERT INTO {fixtures[0]} VALUES (99999, 'keep')")
            try:
                await db_backup.restore_archive(pool, archive)
            except ValueError as exc:
                assert "sample" in str(exc)
            else:
                raise AssertionError("renamed column accepted")
            assert await pool.fetchval(f"SELECT value FROM {fixtures[0]} WHERE id=99999") == "keep"
            assert await pool.fetchval("SELECT count(*) FROM sample") == 2
        assert await pool.fetchval("SELECT to_regnamespace('restore_drill_tmp')") is None
        print(json.dumps({"tables": drill["tables"], "correct_values": 4 if correct else 0,
                          "rename_reported": not renamed["ok"],
                          "metadata_reads_per_drill": metadata_reads,
                          "drill_p95_ms": round(percentile(samples, .95), 2)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin) as dsn:
        asyncio.run(run(dsn, args.baseline))
