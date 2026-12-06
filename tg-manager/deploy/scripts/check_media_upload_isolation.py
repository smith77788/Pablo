"""Verify signed phone uploads and anonymous link expiry on disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
from pathlib import Path
from random import Random
from time import perf_counter
from urllib.parse import urlsplit

import asyncpg
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer
from check_crm_read_path import ROOT, percentile, postgres

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
    "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082"
)
TOKEN = "1:synthetic-media-check"
LOCKED = "1".rjust(32, "0")
OTHER = 8200
BATCH = range(12)


async def run(dsn: str, baseline: bool) -> None:
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import media_uploads as mu
    from services import mini_app_media
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=3, max_size=8) as pool:
        await pool.execute((ROOT / "schema_v296_media_uploads.sql").read_text())
        retry_schema = ROOT / "schema_v413_media_retry_fingerprint.sql"
        if retry_schema.exists():
            await pool.execute(retry_schema.read_text())
        await pool.execute("""
            INSERT INTO media_uploads (token, owner_id, mime, size_bytes, data, created_at)
            SELECT lpad(i::text,32,'0'), $1, 'image/png', octet_length($2::bytea),
                   $2, now() - interval '8 days' + make_interval(secs => i)
            FROM generate_series(1,4096) i
        """, OTHER, PNG)
        committed = []

        @web.middleware
        async def lose_reply(request, handler):
            response = await handler(request)
            if request.headers.get("X-Lose-Fixture-Reply") and response.status == 200:
                committed.append(json.loads(response.text)["url"])
                return web.json_response({"error": "fixture gateway disconnected"}, status=502)
            return response

        app = web.Application(middlewares=[lose_reply])
        mini_app_media.setup_routes(app, pool)

        async with TestClient(TestServer(app)) as client:
            async def upload(owner, data=PNG, lose_reply=False):
                fields = FormData()
                fields.add_field("file", data, filename="photo.png", content_type="image/png")
                headers = {"Authorization": "Bearer " + make_token(owner, TOKEN)} if owner else {}
                if lose_reply:
                    headers["X-Lose-Fixture-Reply"] = "1"
                t0 = perf_counter()
                async with client.post("/api/miniapp/media/upload", headers=headers, data=fields) as response:
                    return response.status, await response.json(), (perf_counter()-t0)*1000

            async def retrieve(path, status=200):
                async with client.get(path) as response:
                    assert response.status == status, (response.status, await response.read())
                    return await response.read(), response.headers.copy()

            async with pool.acquire() as holder, holder.transaction():
                await holder.fetchval("SELECT token FROM media_uploads WHERE token=$1 FOR UPDATE", LOCKED)
                pending = [asyncio.create_task(upload(8300+i)) for i in BATCH]
                done, _ = await asyncio.wait(pending, timeout=2)
                # If fixed, the batch completed while the lock was still held.
                assert len(done) == (0 if baseline else len(BATCH)), len(done)
                if not baseline:
                    assert await holder.fetchval("SELECT count(*) FROM media_uploads WHERE owner_id=$1",
                                                 OTHER) == 4096-len(BATCH)*mu._CLEANUP_BATCH
                    # Expired even though a physical row is still present and locked.
                    await retrieve("/media/u/" + LOCKED, status=404)
            results = await asyncio.wait_for(asyncio.gather(*pending), timeout=10)
            assert all(status == 200 and obj["size"] == len(PNG) for status,obj,_ in results)
            link = urlsplit(results[0][1]["url"]).path
            data, headers = await retrieve(link)
            assert data == PNG and headers["Content-Type"] == "image/png"
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert re.search(r"max-age=86400\b", headers["Cache-Control"])
            await pool.execute("""
                UPDATE media_uploads SET created_at=now()-interval '7 days'+interval '12 seconds'
                WHERE token=$1
            """, link.split("/")[-1])
            data, headers = await retrieve(link)
            assert data == PNG
            match = re.search(r"max-age=(\d+)", headers["Cache-Control"])
            assert match
            cache_time = int(match[1])
            if baseline:
                assert cache_time == 86400
            else:
                assert 0 <= cache_time <= 12
            if not baseline:
                assert "must-revalidate" in headers["Cache-Control"]
            await pool.execute("UPDATE media_uploads SET created_at=now()-interval '8 days' WHERE token=$1",
                               link.split("/")[-1])
            await retrieve(link, status=404)
            p95 = percentile([x[2] for x in results], .95)
            print(f"{len(done)}/12 completed under lock; p95={p95:.2f} ms incl. lock hold; "
                  f"cache TTL with 12s left={cache_time}s")

            if not baseline:
                blob = PNG + Random(42).randbytes(2 * 1024 * 1024)
                first_status, discarded, _ = await upload(8870, blob, lose_reply=True)
                assert first_status == 502 and "url" not in discarded and len(committed) == 1
                token = urlsplit(committed[0]).path.split("/")[-1]
                created = await pool.fetchval("SELECT created_at FROM media_uploads WHERE token=$1", token)
                retries = await asyncio.gather(*(upload(8870, blob) for _ in BATCH))
                assert all(status == 200 for status, _, _ in retries)
                urls = {obj["url"] for _, obj, _ in retries} | {committed[0]}
                rows, used_bytes = await pool.fetchrow(
                    "SELECT count(*), sum(size_bytes) FROM media_uploads WHERE owner_id=8870")
                fixed = retry_schema.exists()
                assert len(urls) == rows == (1 if fixed else 1 + len(BATCH))
                assert used_bytes == len(blob) * rows
                assert await pool.fetchval("SELECT created_at FROM media_uploads WHERE token=$1", token) == created
                data, _ = await retrieve(urlsplit(retries[0][1]["url"]).path)
                assert data == blob
                status, other, _ = await upload(8871, blob)
                assert status == 200 and other["url"] not in urls
                print(f"12 repeated visible uploads: links={len(urls)}, stored_bytes={used_bytes}, "
                      f"retry p95={percentile([r[2] for r in retries], .95):.2f} ms")
                assert (await upload(None))[0] == 401
                assert (await upload(8999,b"not a photo"))[0] == 400
                # Count and byte quotas remain exact with concurrent uploads.
                mu.OWNER_MAX_FILES = 2
                count = await asyncio.gather(*(upload(8900, PNG + bytes([i])) for i in BATCH))
                assert sorted(r[0] for r in count) == [200]*2 + [400]*10
                mu.OWNER_QUOTA_BYTES = len(PNG)
                async with pool.acquire() as holder, holder.transaction():
                    # A locked expired object of this same owner cannot fill its quota.
                    # Its row was unlinked by later batches, so use an isolated old fixture.
                    await pool.execute("""
                        INSERT INTO media_uploads (token,owner_id,mime,size_bytes,data,created_at)
                        VALUES ($1,$2,'image/png',$3,$4,
                                                         now()-interval '9 days')
                    ""","2"*32,8901,len(PNG),PNG)
                    await holder.fetchval("SELECT token FROM media_uploads WHERE token=$1 FOR UPDATE","2"*32)
                    status, obj, _ = await asyncio.wait_for(upload(8901),timeout=2)
                    assert status == 200 and obj["size"] == len(PNG)
                    assert (await upload(8901, PNG + b"x"))[0] == 400
                assert (await upload(8902))[0] == 200
                print("Owner quotas hold, expired rows do not count, and unauthenticated upload is denied")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--observe-baseline", action="store_true", help="Run on the unpatched service")
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn, args.observe_baseline))
