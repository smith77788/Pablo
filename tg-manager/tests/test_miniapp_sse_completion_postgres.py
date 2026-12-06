"""Real owner/generation joins; SSE optional context uses bounded local DB reads."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from statistics import median
from time import perf_counter
from urllib.parse import urlsplit

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services import mini_app_api, mini_app_sse_completion as batch, op_chain, op_quick_actions


@pytest.mark.asyncio
async def test_quick_actions_batch_evidence_and_actual_stream(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable loopback PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    conn = await asyncpg.connect(dsn)
    now = datetime.now(timezone.utc) - timedelta(seconds=60)
    try:
        await conn.execute("""
            CREATE TEMP TABLE operation_queue (
                id bigint PRIMARY KEY, owner_id bigint, op_type text, status text,
                label text, finished_at timestamptz, created_at timestamptz,
                total_items int, done_items int, error_msg text, params jsonb, result jsonb
            )
        """)
        seeds = [
            (1, 71, "check_accounts_health", "done", {"ok": 1}),
            (2, 71, "check_accounts_health", "failed", {"reason": "fixture failure"}),
            (3, 71, "deploy_network", "partial", {"project_publish_scope_refused": "sample"}),
            (4, 72, "check_accounts_health", "done", {"foreign": "fictional", "ok": 1}),
            (5, 71, "check_accounts_health", "done", {"ok": 1, "padding": "x" * 35000}),
            (6, 71, "check_accounts_health", "done", {"ok": 1}),
        ]
        await conn.executemany("""
            INSERT INTO operation_queue VALUES ($1,$2,$3,$4,'fixture',$5,$5,1,1,NULL,'{}',$6::jsonb)
        """, [(oid, own, typ, st, now + timedelta(seconds=oid), json.dumps(res))
              for oid, own, typ, st, res in seeds])
        operations = [dict(x) for x in await conn.fetch(
            "SELECT id, op_type, status, finished_at FROM operation_queue ORDER BY id")]

        class Meter:
            def __init__(self, delay=0):
                self.delay = delay
                self.batches = self.singles = 0
                self.reject_batch = False

            async def fetch(self, q, *args):
                if q == batch._BATCH_SQL:
                    self.batches += 1
                    if self.reject_batch:
                        raise OSError("fixture DB failure")
                    if self.delay:
                        await asyncio.sleep(self.delay)
                return await conn.fetch(q, *args)

            async def fetchrow(self, q, *args):
                self.singles += 1
                if self.delay:
                    await asyncio.sleep(self.delay)
                return await conn.fetchrow(q, *args)

        meter = Meter()
        stale = dict(operations[-1], finished_at=now)
        mismatched = [*operations[:-1], stale]
        rows = await batch.load_batch(meter, 71, mismatched)
        assert set(rows) == {1, 2, 3, 5}
        assert rows[5]["fits"] is False and rows[5]["result"] is None and rows[5]["params"] is None
        for op in mismatched:
            got = await batch.actions_for(meter, 71, op, rows)
            if op["id"] in (4, 6):
                assert got == []
            else:
                exact = await conn.fetchrow("SELECT params,result FROM operation_queue WHERE id=$1", op["id"])
                assert got == op_quick_actions.suggest(
                    op["op_type"],op["status"],op_chain.as_dict(exact["result"]),
                    op_id=op["id"],params=op_chain.as_dict(exact["params"]))
        assert (meter.batches, meter.singles) == (1, 1)
        for edited in (dict(operations[0], op_type="contacts_sync"), dict(operations[0], status="failed")):
            assert await batch.load_batch(meter, 71, [edited]) == {}
        suggest = op_quick_actions.suggest
        with monkeypatch.context() as patch:
            def one_corrupt_receipt(*args, **kwargs):
                if kwargs["op_id"] == 1:
                    raise ValueError("bad fixture")
                return suggest(*args, **kwargs)

            patch.setattr(op_quick_actions, "suggest", one_corrupt_receipt)
            assert await batch.actions_for(meter, 71, operations[0], rows) == []
            assert await batch.actions_for(meter, 71, operations[1], rows)
        # Another generation won between the projection and wide fallback.
        await conn.execute("UPDATE operation_queue SET finished_at = now() WHERE id=5")
        assert await batch.actions_for(meter, 71, operations[4], rows) == []
        assert await batch.load_batch(meter, 71, []) == {}
        before = meter.singles
        meter.reject_batch = True
        unavailable = await batch.load_batch(meter, 71, operations)
        assert await batch.actions_for(meter, 71, operations[0], unavailable) == []
        assert meter.singles == before
        meter.reject_batch = False

        async def stats(*args):
            return {}

        monkeypatch.setattr(mini_app_api, "_stats", stats)
        monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 71)
        monkeypatch.setattr(mini_app_api, "_wants_platform_scope", lambda *args: False)
        monkeypatch.setattr(mini_app_api, "SSE_TICK_SECONDS", 0.03)
        app = web.Application()
        actual = Meter()
        mini_app_api.setup_routes(app, actual)
        packets = []
        async with TestClient(TestServer(app)) as h:
            async with h.get("/api/miniapp/events") as resp:
                assert resp.status == 200
                tick = 0
                async with asyncio.timeout(4):
                    async for bline in resp.content:
                        line = bline.decode()
                        if line.startswith(": keepalive"):
                            tick += 1
                            if tick == 2:
                                break
                        if line == "event: op_complete\n":
                            p = json.loads((await resp.content.readline()).decode().removeprefix("data: "))
                            packets.append(p)
        assert [p["id"] for p in packets] == [5, 6, 3, 2, 1]
        assert all("finished_at" not in p and "params" not in p and "result" not in p for p in packets)
        assert packets[2]["project_review_required"] and packets[2]["quick_actions"] == []
        assert packets[3]["summary"] == "fixture failure" and packets[3]["quick_actions"][0]["fn"] == "retryOp"
        assert packets[0]["quick_actions"] and packets[-1]["quick_actions"]
        assert (actual.batches, actual.singles) == (1, 1)

        if os.getenv("INFRAGRAM_SSE_BENCH"):
            await conn.execute("""
                INSERT INTO operation_queue
                SELECT x,71,'check_accounts_health','done','fixture',now(),now(),1,1,
                       NULL,'{}','{"ok":1}' FROM generate_series(100,119) AS x
            """)
            observed = [dict(x) for x in await conn.fetch(
                "SELECT id,op_type,status,finished_at FROM operation_queue WHERE id>=100 ORDER BY id")]
            all_samples = {}
            for artificial in (0.0, 0.010):
                counts = {False: [], True: []}
                for trial in range(8):
                    for grouped in ([False, True] if trial % 2 == 0 else [True, False]):
                        m = Meter(delay=artificial)
                        t0 = perf_counter()
                        if grouped:
                            context = await batch.load_batch(m, 71, observed)
                            outputs = [await batch.actions_for(m,71,op,context) for op in observed]
                            assert (m.batches, m.singles) == (1, 0)
                        else:
                            outputs = []
                            for op in observed:
                                r = await m.fetchrow("SELECT params,result FROM operation_queue WHERE id=$1 AND owner_id=$2",
                                                     op["id"],71)
                                outputs.append(op_quick_actions.suggest(
                                    op["op_type"],op["status"],op_chain.as_dict(r["result"]),
                                    op_id=op["id"],params=op_chain.as_dict(r["params"])))
                            assert (m.batches, m.singles) == (0, 20)
                        counts[grouped].append((perf_counter()-t0)*1000)
                        if grouped == (trial % 2 == 1):
                            expected = outputs
                        else:
                            assert outputs == expected
                all_samples[artificial] = (median(counts[False]), median(counts[True]))
            print("SSE_OPTIONAL_ACTION_READ_ALL_20_MS", all_samples)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_signed_stream_emits_only_saved_recent_owned_stop_once(monkeypatch):
    from services.mini_app_auth import make_token

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable loopback PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("""
            CREATE TEMP TABLE operation_queue (
                id bigint PRIMARY KEY, owner_id bigint, op_type text, status text,
                label text, finished_at timestamptz, created_at timestamptz,
                total_items int, done_items int, error_msg text, params jsonb, result jsonb
            );
            INSERT INTO operation_queue VALUES
                (1,71,'fixture','cancelled','confirmed',now(),now(),3,2,NULL,'{}','{"summary":"saved"}'),
                (2,71,'fixture','cancelled','requested',now(),now(),3,1,NULL,'{}',NULL),
                (3,71,'fixture','cancelled','json-null',now(),now(),3,0,NULL,'{}','null'),
                (4,72,'fixture','cancelled','foreign',now(),now(),3,0,NULL,'{}','{}'),
                (5,71,'fixture','cancelled','old',now()-interval '31 minutes',now(),3,0,NULL,'{}','{}');
        """)

        async def stats(*args):
            return {}

        async def no_actions(*args):
            if len(args) >= 3 and args[2]:
                pytest.fail("cancelled notices must never fetch suggested actions")
            return {}

        monkeypatch.setattr(mini_app_api, "_bot_token", lambda: "fixture-signing-secret-for-sse")
        monkeypatch.setattr(mini_app_api, "_stats", stats)
        monkeypatch.setattr(mini_app_api, "SSE_TICK_SECONDS", 0.1)
        monkeypatch.setattr(batch, "load_batch", no_actions)
        app = web.Application()
        mini_app_api.setup_routes(app, conn)
        async with TestClient(TestServer(app)) as client:
            no_auth = await client.get("/api/miniapp/events")
            assert no_auth.status == 401
            headers = {"Authorization": "Bearer " + make_token(71, "fixture-signing-secret-for-sse")}
            async with client.get("/api/miniapp/events", headers=headers) as resp:
                assert resp.status == 200
                per_tick, current = [], []
                async with asyncio.timeout(4):
                    async for raw in resp.content:
                        if raw == b"event: op_complete\n":
                            current.append(json.loads((await resp.content.readline())[6:]))
                        elif raw.startswith(b": keepalive"):
                            per_tick.append(current)
                            current = []
                            if len(per_tick) == 1:
                                await conn.execute(
                                    "UPDATE operation_queue SET result='{\"summary\":\"now saved\"}' WHERE id=2",
                                )
                            if len(per_tick) == 3:
                                break
        assert [[p["id"] for p in tick] for tick in per_tick] == [[1], [2], []]
        for packet in per_tick[0] + per_tick[1]:
            assert packet["status"] == "cancelled" and packet["lifecycle"] == "stopped"
            assert packet["quick_actions"] == []
            assert "finished_at" not in packet and "result" not in packet
        assert per_tick[1][0]["summary"] == "now saved"
    finally:
        await conn.close()
