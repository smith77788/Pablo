"""Большие файлы в облаке: приём частями, продолжение, отдача отрезков.

Раньше файл целиком держался в памяти (предел 50 МБ), обрыв связи начинал загрузку
сначала, а видео нельзя было перемотать, не скачав.
"""
from __future__ import annotations

import asyncio
import os

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, tg_cloud, tg_cloud_fleet
from services import tg_cloud_organizer as org
from services import tg_cloud_uploads as up
from services.mini_app_auth import make_token
from tests.test_cloud_organizer_postgres import DSN, OTHER, OWNER, _names, _run, _used

live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
PART = 1000


@pytest.fixture(autouse=True)
def small_parts(monkeypatch):
    monkeypatch.setattr(up, "PART_SIZE", PART)


def _piece(data, n):
    return data[n * PART:(n + 1) * PART]


async def _send(pool, data, name="v.mp4", key="k"):
    st = await up.start(pool, OWNER, name, len(data), key)
    for n in range(st["parts"]):
        if n not in st["received"]:
            await up.put_part(pool, OWNER, st["id"], n, _piece(data, n))
    return await up.finish(pool, OWNER, st["id"])


async def _blobs(pool):
    return await pool.fetchval("SELECT count(*) FROM tg_cloud_blobs WHERE owner_id=$1", OWNER)


@pytest.mark.parametrize(("header", "want"), [
    (None, None), ("bytes=0-", (0, 99)), ("bytes=10-19", (10, 19)), ("bytes=90-500", (90, 99)),
    ("bytes=-10", (90, 99)), ("bytes=-500", (0, 99)), ("bytes=0-1,5-6", None),
    ("bytes=9-3", None), ("bytes=-", None), ("bytes=a-b", None), ("items=0-1", None)])
def test_range_header(header, want):
    assert up.parse_range(header, 100) == want


@pytest.mark.parametrize("header", ["bytes=100-", "bytes=-0"])
def test_range_outside_the_file(header):
    with pytest.raises(ValueError):
        up.parse_range(header, 100)


@live
def test_upload_resumes_and_reads_back():
    async def scenario(pool):
        data = os.urandom(3500)
        st = await up.start(pool, OWNER, "v.mp4", len(data), "k")
        assert (st["parts"], st["received"]) == (4, [])
        for n in (3, 1, 1):          # любой порядок, повтор безопасен
            await up.put_part(pool, OWNER, st["id"], n, _piece(data, n))
        assert await _blobs(pool) == 2 * tg_cloud.target_replicas()
        assert await _names(pool) == [] and await _used(pool) == 0
        assert (await org.overview(pool, OWNER))["files"] == 0
        assert (await up.active(pool, OWNER))[0]["received_bytes"] == 1500
        with pytest.raises(org.OrganizerError):
            await up.finish(pool, OWNER, st["id"])
        # Починка копий не должна объявить недогруженный файл готовым.
        await tg_cloud.heal_file(pool, OWNER, st["id"])
        again = await up.start(pool, OWNER, "v.mp4", len(data), "k")
        assert again["id"] == st["id"] and again["received"] == [1, 3]
        f = await _send(pool, data)
        assert f["id"] == st["id"] and f["status"] == "stored" and await _used(pool) == 3500
        assert (await up.finish(pool, OWNER, st["id"]))["id"] == st["id"]
        assert await _used(pool) == 3500, "повтор finish не должен списать место дважды"
        assert await tg_cloud.retrieve_file(pool, OWNER, f["id"]) == data
        assert await tg_cloud.verify_file(pool, OWNER, f["id"])
        for a, b in ((0, 3499), (0, 0), (999, 1000), (1500, 3100), (3499, 3499)):
            got = b"".join([p async for p in up.read_range(pool, OWNER, f["id"], a, b)])
            assert got == data[a:b + 1], (a, b)
        # Тот же файл ещё раз: место не тратится, лишние части стёрты.
        before = await _blobs(pool)
        twin = await _send(pool, data, "copy.mp4", "k2")
        assert twin["duplicate"] and twin["id"] == f["id"]
        assert await _used(pool) == 3500 and await _blobs(pool) == before
    _run(scenario)


@live
def test_wrong_parts_and_strangers_are_refused():
    async def scenario(pool):
        data = os.urandom(2500)
        st = await up.start(pool, OWNER, "a", len(data), "k")
        await up.put_part(pool, OWNER, st["id"], 0, _piece(data, 0))
        for who, n, body in ((OWNER, 0, b"x" * PART), (OWNER, 1, b"short"), (OWNER, 3, b""),
                             (OWNER, -1, b""), (OTHER, 1, _piece(data, 1))):
            with pytest.raises(org.OrganizerError):
                await up.put_part(pool, who, st["id"], n, body)
        for work in (up.finish(pool, OTHER, st["id"]), up.cancel(pool, OTHER, st["id"])):
            with pytest.raises(org.OrganizerError):
                await work
        assert await org.apply_action(pool, OWNER, "trash", [st["id"]]) == 0
    _run(scenario)


@live
def test_quota_counts_unfinished_files_and_cancel_frees_it():
    async def scenario(pool):
        await tg_cloud.set_paid(pool, OWNER, True, limit_bytes=5000)
        st = await up.start(pool, OWNER, "a", 3000, "a")
        await up.put_part(pool, OWNER, st["id"], 0, b"a" * PART)
        with pytest.raises(tg_cloud.QuotaExceeded):
            await up.start(pool, OWNER, "b", 3000, "b")
        await tg_cloud.store_file(pool, OWNER, "small", b"s" * 100)
        await up.cancel(pool, OWNER, st["id"])
        assert await _used(pool) == 100, "отмена не должна вычесть то, что не списывали"
        assert await _blobs(pool) == tg_cloud.target_replicas()
        await up.start(pool, OWNER, "b", 3000, "b")
        with pytest.raises(tg_cloud.QuotaExceeded):
            await up.start(pool, OWNER, "huge", up.max_upload_bytes() + 1, "h")
    _run(scenario)


@live
def test_part_that_arrives_after_cancel_leaves_no_bytes():
    class Late(tg_cloud.DbTransport):
        async def put(self, pool, owner_id, file_id, *a, **kw):
            loc = await super().put(pool, owner_id, file_id, *a, **kw)
            await up.cancel(pool, owner_id, file_id)
            return loc

    async def scenario(pool):
        st = await up.start(pool, OWNER, "a", 2000, "a")
        with pytest.raises(org.OrganizerError):
            await up.put_part(pool, OWNER, st["id"], 0, b"a" * PART, Late())
        assert await _blobs(pool) == 0
    _run(scenario)


@live
def test_abandoned_upload_is_erased_and_a_finished_one_is_not():
    async def scenario(pool):
        done = await _send(pool, os.urandom(1500), key="done")
        st = await up.start(pool, OWNER, "a", 2000, "a")
        await up.put_part(pool, OWNER, st["id"], 0, b"a" * PART)
        assert await up.purge_stale(pool) == 0
        await pool.execute("UPDATE tg_cloud_files SET updated_at=now()-interval '4 days' "
                           "WHERE owner_id=$1", OWNER)
        assert await up.purge_stale(pool) == 1
        assert await tg_cloud.delete_file(pool, OWNER, done["id"], only_uploading=True) is False
        assert await tg_cloud.verify_file(pool, OWNER, done["id"]) and await _used(pool) == 1500
    _run(scenario)


@live
def test_files_from_the_database_survive_the_switch_to_channels():
    async def scenario(pool):
        f = await tg_cloud.store_file(pool, OWNER, "old", b"before the switch")
        fleet = tg_cloud_fleet.FleetTransport(OWNER, candidates=[])
        assert await tg_cloud.retrieve_file(pool, OWNER, f["id"], fleet) == b"before the switch"
        await tg_cloud.delete_file(pool, OWNER, f["id"], fleet)
        assert await _blobs(pool) == 0
    _run(scenario)


@live
def test_http_upload_ranges_and_honest_break(monkeypatch):
    key = "123456:synthetic-cloud-big"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    base = "/api/miniapp/cloud"
    data = os.urandom(3500)

    async def scenario(pool):
        app = web.Application()
        mini_app_api.setup_routes(app, pool)      # весь слой мини-аппа со сжатием
        auth = {"Authorization": "Bearer " + make_token(OWNER, key)}
        async with TestClient(TestServer(app)) as c:
            async def post(path, status=200, **kw):
                r = await c.post(base + path, headers=auth, **kw)
                assert r.status == status, await r.text()
                return await r.json()

            def form(body):
                fd = FormData()
                fd.add_field("file", body, filename="p")
                return fd

            folder = (await post("/folders", json={"name": "Видео"}))["folder"]["id"]
            st = await post("/uploads", json={"name": "кино.mp4", "size": 3500, "key": "k"})
            assert (await c.post(f"{base}/uploads/{st['id']}/parts/0", data=form(b"x"))).status == 401
            await post(f"/uploads/{st['id']}/parts/0", 413, data=form(b"x" * (PART + 1)))
            await post(f"/uploads/{st['id']}/parts/x", 400, data=form(b"x"))
            for bad in ({"size": 0, "key": "k"}, {"size": 5, "key": ""}, {"size": "x", "key": "k"}):
                await post("/uploads", 400, json=bad)
            assert (await c.get(f"{base}/file/{st['id']}/download", headers=auth)).status == 404
            for n in range(st["parts"]):
                await post(f"/uploads/{st['id']}/parts/{n}", data=form(_piece(data, n)))
            done = await post(f"/uploads/{st['id']}/finish", json={"folder_id": folder})
            assert await _names(pool, folder_id=folder) == ["кино.mp4"]
            url = f"{base}/file/{done['file']['id']}/download"
            r = await c.get(url, headers=auth)
            assert (r.status, await r.read()) == (200, data)
            assert r.headers["Accept-Ranges"] == "bytes" and r.content_length == 3500
            r = await c.get(url, headers={**auth, "Range": "bytes=900-2100"})
            assert (r.status, await r.read()) == (206, data[900:2101])
            assert r.headers["Content-Range"] == "bytes 900-2100/3500"
            r = await c.get(url, headers={**auth, "Range": "bytes=9999-"})
            assert r.status == 416 and r.headers["Content-Range"] == "bytes */3500"
            # Пропал последний кусок: половина файла не должна сойти за целый.
            await pool.execute("DELETE FROM tg_cloud_blobs WHERE owner_id=$1 AND locator LIKE '%:3:r%'", OWNER)
            with pytest.raises(Exception):
                await (await c.get(url, headers=auth)).read()
            r = await c.get(url, headers={**auth, "Range": "bytes=3200-"})
            assert r.status >= 400 and "application/json" in r.headers["Content-Type"]
    _run(scenario)
