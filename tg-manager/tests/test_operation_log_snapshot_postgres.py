"""Fixture-only signed HTTP and PostgreSQL for the owner's operation log."""
from __future__ import annotations

import asyncio
import os

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
OWNER, OTHER = 9947871, 9947872
SECRET = "123:log-snapshot-fixture"
INSERT = """INSERT INTO operation_log(op_id,step_num,target,status,message,acc_id)
            VALUES($1,$2,$3,$4,$5,$6)"""


class Boundary:
    """Commit a fixture entry immediately after the query that read the counts."""
    def __init__(self, pool):
        self.pool = pool
        self.op = None
        self.queries = 0
        self.fail_optional_labels = False

    def __getattr__(self, key):
        return getattr(self.pool, key)

    async def fetch(self, sql, *args):
        return await self._read(self.pool.fetch, sql, args)

    async def fetchrow(self, sql, *args):
        return await self._read(self.pool.fetchrow, sql, args)

    async def _read(self, read, sql, args):
        self.queries += 1
        if self.fail_optional_labels and sql.startswith("SELECT id, first_name, username, phone"):
            raise asyncpg.PostgresConnectionError("synthetic optional label error")
        rows = await read(sql, *args)
        if self.op and "GROUP BY " in sql and "operation_log" in sql:
            op, self.op = self.op, None
            await self.pool.execute(INSERT, op, 0, "late-entry", "ok", "", None)
        return rows


async def _scenario(monkeypatch):
    from services.mini_app_api import setup_routes
    from services.mini_app_auth import make_token

    monkeypatch.setenv("BOT_TOKEN", SECRET)
    async with asyncpg.create_pool(DSN, min_size=1, max_size=8) as pool:
        wrapped = Boundary(pool)
        app = web.Application()
        prior = os.getenv("INFRAGRAM_LOG_LABELS_BASELINE")
        if prior:
            import importlib.util
            spec = importlib.util.spec_from_file_location("_fixture_operation_log_base", prior)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.setup_routes(app, wrapped)
        else:
            setup_routes(app, wrapped)
        app.on_startup.clear()

        async def new_op(owner):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status)
                   VALUES($1,'mass_edit_channel','done') RETURNING id""", owner)

        async def acc(owner, name):
            return await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str,first_name)"
                " VALUES($1,$2,'fixture',$3) RETURNING id", owner, str(owner), name)

        op, foreign, empty = await new_op(OWNER), await new_op(OTHER), await new_op(OWNER)
        ours, theirs = await acc(OWNER, "Своя запись"), await acc(OTHER, "ЧУЖОЕ ИМЯ")
        await pool.executemany(INSERT, [
            (op, 1, "first", "error", "отказ 50%_x", ours),
            (op, 1, "second", "FAILED", "отказ 50aaax", ours),
            (op, 2, "third", "fail", "отказ 50%_x", theirs),
            (op, 2, "skip-a", "skip", "second root", None),
            (op, 2, "skip-b", "skipped", "", None),
            (op, 3, "explain", "info", "", None),
            (op, 3, "again", "retry", "", None),
            (op, 4, "other-code", "unrecognized", "", None),
            (op, 4, "no-state", None, "", None),
            (op, 4, "timeout", "timeout", "", None),
            (op, 5, "done", "ok", "", None),
            (foreign, 1, "ЧУЖАЯ ЦЕЛЬ", "error", "", theirs),
        ])
        headers = {"Authorization": f"Bearer {make_token(OWNER, SECRET)}"}
        try:
            async with TestClient(TestServer(app)) as client:
                async def get(id=op, **params):
                    res = await client.get(f"/api/miniapp/operation/{id}/log",
                                           params=params, headers=headers)
                    return res.status, await res.json()

                wrapped.op = op
                before = wrapped.queries
                status, first = await get(limit="1")
                db_reads = wrapped.queries - before
                assert status == 200 and first["total"] == 11
                assert first["logs"][0]["target"] == "first", first
                assert db_reads == 1, db_reads
                assert wrapped.op is None
                assert (await get(limit="1"))[1]["logs"][0]["target"] == "late-entry"

                for code in ("error", "failed", "FAIL"):
                    status, body = await get(status=code, limit="2")
                    assert status == 200 and body["counts"]["error"] == 3
                    assert [row["target"] for row in body["logs"]] == ["first", "second"]
                    assert body["page"]["has_more"] is True
                    later = (await get(status=code, offset="2"))[1]
                    assert [row["target"] for row in later["logs"]] == ["third"]
                    assert later["page"]["has_more"] is False
                    assert "ЧУЖОЕ ИМЯ" not in str(later)
                for code, expected in {"info": ["explain"], "retry": ["again"],
                                       "skip": ["skip-a", "skip-b"],
                                       "unknown": ["other-code", "no-state"],
                                       "timeout": ["timeout"]}.items():
                    result = await get(status=code)
                    assert [row["target"] for row in result[1]["logs"]] == expected

                result = await get(q="50%_x", status="error", acc=str(ours))
                assert result[0] == 200 and result[1]["total"] == 1
                assert result[1]["logs"][0]["acc_name"] == "Своя запись"
                assert (await get(foreign))[0] == 404
                fresh_empty = (await get(empty))[1]
                assert fresh_empty["logs"] == [] and not fresh_empty["journal_pruned"]
                await pool.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", empty)
                expired = (await get(empty))[1]
                assert expired["logs"] == [] and expired["journal_pruned"]
                assert (await get(status="unsupported"))[0] == 400
                assert (await get(acc="9223372036854775808"))[0] == 400

                # Unavailable SQL data must not masquerade as an empty owned log.
                await pool.execute("ALTER TABLE operation_log RENAME TO fixture_oplog_offline")
                try:
                    status, broken = await get()
                    assert status == 503 and "logs" not in broken
                finally:
                    await pool.execute("ALTER TABLE fixture_oplog_offline RENAME TO operation_log")
                assert (await get())[1]["total"] == 12

                legacy = "".join(chr(ord("٠") + int(digit)) for digit in str(ours))
                await pool.executemany(INSERT, [
                    (op, 6, str(ours), "ok", "numeric label", None),
                    (op, 7, legacy, "ok", "legacy label", None),
                    (op, 8, str(theirs), "ok", "foreign numeric label", None),
                ])
                old_reads = wrapped.queries
                n = await get(q="numeric label")
                assert wrapped.queries - old_reads == 1
                assert [r["target"] for r in n[1]["logs"]] == ["Своя запись",str(theirs)]
                assert n[1]["logs"][0]["acc_name"] is None
                assert all("target_key" not in r for r in n[1]["logs"])
                old_reads = wrapped.queries
                legacy_name = await get(q="legacy label")
                assert wrapped.queries - old_reads == 2
                assert legacy_name[1]["logs"][0]["target"] == "Своя запись"
                wrapped.fail_optional_labels = True
                status, unresolved = await get(q="legacy label")
                assert status == 200 and unresolved["logs"][0]["target"] == legacy
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=ANY($1::bigint[])", [OWNER, OTHER])
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=ANY($1::bigint[])", [OWNER, OTHER])


def test_operation_log_uses_one_snapshot_and_consistent_filters(monkeypatch):
    asyncio.run(_scenario(monkeypatch))


@pytest.mark.skipif(os.getenv("INFRAGRAM_LOG_BENCH") != "1", reason="opt-in local benchmark")
def test_benchmark_journal_on_120000_rows(monkeypatch):
    """HTTP benchmark, no external connections. Warmup then 24 measured reads per mode."""
    from statistics import median
    from time import perf_counter

    from services.mini_app_api import setup_routes
    from services.mini_app_auth import make_token

    monkeypatch.setenv("BOT_TOKEN", SECRET)

    async def run():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=4) as pool:
            owner = OWNER + 10
            op = await pool.fetchval(
                "INSERT INTO operation_queue(owner_id,op_type,status)"
                " VALUES($1,'mass_edit_channel','done') RETURNING id", owner)
            try:
                await pool.execute(
                    """INSERT INTO operation_log(op_id,step_num,target,status,message)
                       SELECT $1,i % 4,'resource-'||i,
                              CASE WHEN i % 10=0 THEN 'error' ELSE 'ok' END,
                              CASE WHEN i % 10=0 THEN 'Не обновлено' ELSE 'Проверено' END
                         FROM generate_series(1,120000) i""", op)
                await pool.execute("ANALYZE operation_log")
                wrapped = Boundary(pool)
                app = web.Application()
                setup_routes(app, wrapped)
                app.on_startup.clear()
                async with TestClient(TestServer(app)) as client:
                    auth = {"Authorization": f"Bearer {make_token(owner, SECRET)}"}
                    for filters in ({}, {"status": "error"}, {"status": "error", "q": "resource-119"}):
                        times = []
                        reads = set()
                        for i in range(27):
                            before = wrapped.queries
                            start = perf_counter()
                            res = await client.get(f"/api/miniapp/operation/{op}/log",
                                                   params={"limit": 200, **filters}, headers=auth)
                            assert res.status == 200 and (await res.json())["logs"]
                            if i >= 3:
                                times.append((perf_counter() - start) * 1000)
                                reads.add(wrapped.queries - before)
                        print(filters, f"median={median(times):.2f}ms p95={sorted(times)[22]:.2f}ms",
                              f"SQL reads={sorted(reads)}")
            finally:
                await pool.execute("DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2", op, owner)

    asyncio.run(run())


def test_operation_read_routes_reject_ids_the_queue_cannot_hold(monkeypatch):
    from services.mini_app_api import setup_routes
    from services.mini_app_auth import make_token

    async def check():
        monkeypatch.setenv("BOT_TOKEN", SECRET)
        headers = {"Authorization": f"Bearer {make_token(OWNER, SECRET)}"}
        other = {"Authorization": f"Bearer {make_token(OTHER, SECRET)}"}
        last = 2**31 - 1
        async with asyncpg.create_pool(DSN, min_size=1, max_size=4) as pool:
            await pool.execute(
                "INSERT INTO operation_queue(id,owner_id,op_type,status) VALUES($1,$2,'check_accounts','done')",
                last, OWNER)
            await pool.execute(INSERT, last, 1, "Fixture data", "ok", "", None)
            try:
                wrapped = Boundary(pool)
                app = web.Application()
                setup_routes(app, wrapped)
                app.on_startup.clear()
                paths = ("", "?view=live", "/log", "/log.csv")
                async with TestClient(TestServer(app)) as client:
                    seen = {}
                    before = wrapped.queries
                    for raw in (str(2**31), str(2**63), "-1", "0"):
                        for suffix in paths:
                            res = await client.get(f"/api/miniapp/operation/{raw}{suffix}", headers=headers)
                            seen[(raw, suffix)] = res.status
                    assert set(seen.values()) == {400}, seen
                    assert wrapped.queries == before

                    for suffix in paths:
                        root = f"/api/miniapp/operation/{last}{suffix}"
                        owner = await client.get(root, headers=headers)
                        assert owner.status == 200
                        assert (await client.get(root, headers=other)).status == 404
            finally:
                await pool.execute("DELETE FROM operation_log WHERE op_id=$1", last)
                await pool.execute("DELETE FROM operation_queue WHERE id=$1", last)

    asyncio.run(check())
