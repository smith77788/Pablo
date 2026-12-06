"""Медиа с устройства: тип по содержимому, квота, срок жизни (живой Postgres)."""
import asyncio
import os
from pathlib import Path

import pytest
from services import media_uploads as mu

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
ROOT = Path(__file__).resolve().parents[1]
OWNER = 661001
requires_pg = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
MP4 = b"\0\0\0\x18ftypisom" + b"\0" * 64

_LOOP = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
    return _LOOP.run_until_complete(coro)


def test_type_comes_from_the_bytes_not_the_name():
    assert mu.sniff_mime(PNG[:16]) == "image/png"
    assert mu.sniff_mime(b"\xff\xd8\xff\xe0" + b"\0" * 12) == "image/jpeg"
    assert mu.sniff_mime(b"RIFF\0\0\0\0WEBPVP8 ") == "image/webp"
    assert mu.sniff_mime(MP4[:16]) == "video/mp4"
    assert mu.sniff_mime(b"\0\0\0\x14ftypqt  ") == "video/quicktime"
    for junk in (b"<html><script>", b"%PDF-1.7", b"MZ\x90\0", b"<svg xmlns="):
        assert mu.sniff_mime(junk) is None
    assert not mu.valid_token("../../etc/passwd")
    assert mu.public_url("https://x.io/", "t") == "https://x.io/media/u/t"


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    sql = "\n".join((ROOT / filename).read_text() for filename in (
        "schema_v296_media_uploads.sql", "schema_v413_media_retry_fingerprint.sql",
    ))

    async def _mk():
        setup = await asyncpg.connect(DSN)
        try:
            await setup.execute("CREATE SCHEMA IF NOT EXISTS mediatest")
        finally:
            await setup.close()
        p = await asyncpg.create_pool(DSN, min_size=1, max_size=4,
                                      server_settings={"search_path": "mediatest"})
        await p.execute(sql)
        return p

    p = _run(_mk())
    yield p
    _run(p.execute("DELETE FROM media_uploads"))
    _run(p.close())


@requires_pg
def test_an_upload_gets_a_link_and_is_served_back(pool):
    _run(pool.execute("DELETE FROM media_uploads"))
    res = _run(mu.store(pool, OWNER, PNG))
    assert mu.valid_token(res["token"]) and res["mime"] == "image/png"
    mime, data, remaining = _run(mu.load_public(pool, res["token"]))
    assert (mime, data) == ("image/png", PNG)
    assert 86_400 < remaining <= mu.TTL_DAYS * 86_400
    assert _run(mu.load_public(pool, "x" * mu.TOKEN_LEN)) is None


@requires_pg
def test_not_media_and_empty_files_are_refused(pool):
    for blob in (b"", b"<html><script>alert(1)</script>"):
        with pytest.raises(mu.UploadRejected):
            _run(mu.store(pool, OWNER, blob))


@requires_pg
def test_the_quota_holds_and_old_files_expire(pool, monkeypatch):
    _run(pool.execute("DELETE FROM media_uploads"))
    monkeypatch.setattr(mu, "OWNER_MAX_FILES", 2)
    first = _run(mu.store(pool, OWNER, MP4))
    _run(mu.store(pool, OWNER, PNG))
    with pytest.raises(mu.UploadRejected):
        _run(mu.store(pool, OWNER, PNG + b"new"))
    _run(mu.store(pool, OWNER + 1, PNG))  # квота — своя у каждого
    _run(pool.execute(
        "UPDATE media_uploads SET created_at = now() - interval '8 days' WHERE token=$1",
        first["token"]))
    assert _run(mu.load_public(pool, first["token"])) is None
    _run(mu.store(pool, OWNER, MP4))  # просроченный освободил место
    assert not _run(pool.fetchval(
        "SELECT count(*) FROM media_uploads WHERE token=$1", first["token"]))


@requires_pg
def test_upload_does_not_wait_for_expired_row_owned_elsewhere(pool):
    async def run():
        await pool.execute("DELETE FROM media_uploads")
        old = await mu.store(pool, OWNER, PNG)
        await pool.execute(
            "UPDATE media_uploads SET created_at=now()-interval '8 days' WHERE token=$1",
            old["token"])
        async with pool.acquire() as conn, conn.transaction():
            assert await conn.fetchval(
                "SELECT token FROM media_uploads WHERE token=$1 FOR UPDATE", old["token"])
            new = await asyncio.wait_for(mu.store(pool, OWNER + 1, PNG), timeout=2)
            assert (await mu.load_public(pool, new["token"]))[1] == PNG
            assert await mu.load_public(pool, old["token"]) is None
            assert await conn.fetchval(
                "SELECT count(*) FROM media_uploads WHERE token=$1", old["token"]) == 1

    _run(run())


@requires_pg
def test_same_upload_can_be_recovered_at_quota_without_extending_its_link(pool, monkeypatch):
    async def run():
        await pool.execute("DELETE FROM media_uploads")
        first = await mu.store(pool, OWNER, PNG)
        created = await pool.fetchval("SELECT created_at FROM media_uploads WHERE token=$1", first["token"])
        for result in await asyncio.gather(*(mu.store(pool, OWNER, PNG) for _ in range(12))):
            assert result == first
        with pytest.raises(mu.UploadRejected):
            await mu.store(pool, OWNER, PNG[:-1] + b"x")
        assert await pool.fetchval("SELECT created_at FROM media_uploads WHERE token=$1", first["token"]) == created
        assert await pool.fetchval("SELECT count(*) FROM media_uploads WHERE owner_id=$1", OWNER) == 1
        other = await mu.store(pool, OWNER + 1, PNG)
        assert other["token"] != first["token"]
        assert (await mu.load_public(pool, other["token"]))[1] == PNG

    monkeypatch.setattr(mu, "OWNER_MAX_FILES", 1)
    monkeypatch.setattr(mu, "OWNER_QUOTA_BYTES", len(PNG))
    _run(run())


@requires_pg
def test_old_rows_and_links_remain_usable_but_are_not_reused(pool):
    async def run():
        await pool.execute("DELETE FROM media_uploads")
        # Exact old writer contract: no digest sent.
        legacy = "L" * mu.TOKEN_LEN
        await pool.execute("""
            INSERT INTO media_uploads (token, owner_id, mime, size_bytes, data)
            VALUES ($1,$2,'image/png',$3,$4)
        """, legacy, OWNER, len(PNG), PNG)
        first = await mu.store(pool, OWNER, PNG)
        assert first["token"] != legacy
        await pool.execute(
            "UPDATE media_uploads SET created_at=now()-interval '11 minutes' WHERE token=$1", first["token"])
        latest = await mu.store(pool, OWNER, PNG)
        assert len({legacy, first["token"], latest["token"]}) == 3
        for token in (legacy, first["token"], latest["token"]):
            assert (await mu.load_public(pool, token))[1] == PNG

    _run(run())


@requires_pg
def test_signed_media_receipt_recovers_committed_upload_without_retransmit(pool, monkeypatch):
    import hashlib
    import json
    from statistics import median
    from time import perf_counter

    from aiohttp import FormData, web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api
    from services.mini_app_auth import make_token

    secret = "1:synthetic-media-receipt"
    monkeypatch.setenv("BOT_TOKEN", secret)

    async def run():
        await pool.execute("DELETE FROM media_uploads")
        app = web.Application()
        mini_app_api.setup_routes(app, pool)
        media = MP4 + b"\x42" * (18 * 1024 * 1024 - len(MP4))
        digest = hashlib.sha256(media).hexdigest()
        receipt_payload = len(json.dumps({"sha256": digest}, separators=(",", ":")))
        assert receipt_payload == 77
        receipt_path = "/api/miniapp/media/receipt"
        upload_path = "/api/miniapp/media/upload"
        async with TestClient(TestServer(app)) as client:
            async def request(path, owner=OWNER, **kwargs):
                auth = {"Authorization": "Bearer " + make_token(owner, secret)} if owner else {}
                async with client.post(path, headers=auth, **kwargs) as resp:
                    return resp.status, await resp.json(), dict(resp.headers)

            async def upload(owner=OWNER):
                data = FormData()
                data.add_field("file", media, filename="fixture.mp4", content_type="video/mp4")
                return await request(upload_path, owner, data=data)

            assert (await request(receipt_path, None, json={"sha256": digest}))[0] == 401
            assert (await request(receipt_path, json={"sha256": digest}))[0] == 404
            assert (await request(receipt_path, json={"sha256": "a" * 65}))[0] == 400
            assert (await request(receipt_path, json=[]))[0] == 400
            assert (await request(receipt_path, data=b"{"))[0] == 400
            first_status, first, _ = await upload()
            assert first_status == 200, first
            assert first["size"] == len(media) and first["mime"] == "video/mp4"
            created = await pool.fetchval("SELECT created_at FROM media_uploads WHERE owner_id=$1", OWNER)
            assert (await request(receipt_path, OWNER+1, json={"sha256": digest}))[0] == 404
            assert (await request(receipt_path, json={"sha256": "b" * 64}))[0] == 404

            # Compare a manual retransmit with the recovery approach, alternating
            # order so connection warmup doesn't systematically favor one path.
            upload_ms, receipt_ms = [], []
            for i in range(8):
                for kind in (("upload", "receipt") if i % 2 else ("receipt", "upload")):
                    start = perf_counter()
                    code, result, hdr = await (
                        upload() if kind == "upload" else request(receipt_path, json={"sha256": digest}))
                    elapsed = (perf_counter() - start) * 1000
                    assert code == 200 and result == first
                    assert hdr["Cache-Control"] == "private, no-store"
                    (upload_ms if kind == "upload" else receipt_ms).append(elapsed)

            for status, result, _ in await asyncio.gather(*[
                request(receipt_path, json={"sha256": digest}) for _ in range(12)]):
                assert status == 200 and result == first
            assert await pool.fetchval("SELECT count(*) FROM media_uploads") == 1
            assert await pool.fetchval("SELECT created_at FROM media_uploads WHERE owner_id=$1", OWNER) == created
            print(f"media retry HTTP median: upload={median(upload_ms):.1f}ms "
                  f"receipt={median(receipt_ms):.1f}ms; payload {len(media)} → {receipt_payload} bytes")
            await pool.execute("UPDATE media_uploads SET created_at=now()-interval '11 minutes'")
            assert (await request(receipt_path, json={"sha256": digest}))[0] == 404
            token = first["url"].split("/")[-1]
            assert (await mu.load_public(pool, token))[1] == media

            class Unavailable:
                async def fetchrow(self, *args):
                    raise RuntimeError("synthetic unavailable storage")
            # A query failure is not turned into a negative receipt.
            saved = mu.find_recent
            monkeypatch.setattr(mu, "find_recent", lambda _, owner, finger: saved(Unavailable(), owner, finger))
            assert (await request(receipt_path, json={"sha256": digest}))[0] == 503

    _run(run())
