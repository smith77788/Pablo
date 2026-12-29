"""Порядок в облаке на настоящей базе: корзина, папки, избранное, дубли.

Раньше у файла было одно действие — «удалить безвозвратно», а одинаковый файл
загружался и занимал квоту столько раз, сколько его отправили.
"""
from __future__ import annotations

import asyncio
import os

import asyncpg
import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_catalog, mini_app_cloud, tg_cloud
from services import tg_cloud_organizer as org
from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
OWNER, OTHER = 809201, 809202


def _run(scenario):
    async def go():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=4) as pool:
            async def clear():
                for table in ("tg_cloud_files", "tg_cloud_folders", "tg_cloud_blobs", "tg_cloud_quota"):
                    await pool.execute(
                        f"DELETE FROM {table} WHERE owner_id=ANY($1::bigint[])", [OWNER, OTHER])
            await clear()
            try:
                for who in (OWNER, OTHER):
                    await tg_cloud.set_paid(pool, who, True)
                await scenario(pool)
            finally:
                await clear()
    asyncio.run(go())


async def _put(pool, name="a.txt", data=b"data", owner=OWNER):
    return int((await tg_cloud.store_file(pool, owner, name, data))["id"])


async def _used(pool):
    return (await tg_cloud.get_quota(pool, OWNER))["used_bytes"]


async def _names(pool, **kw):
    files, total = await tg_cloud.manifest_page(pool, OWNER, limit=50, offset=0, **kw)
    assert total == len(files)
    return [f["name"] for f in files]


def test_trash_hides_restores_and_expires():
    async def scenario(pool):
        fid = await _put(pool, "договор.pdf", b"contract")
        assert await org.apply_action(pool, OWNER, "trash", [fid]) == 1
        assert await _names(pool) == []
        assert await _names(pool, view="trash") == ["договор.pdf"]
        assert await _used(pool) == 8, "файл в корзине ещё лежит в хранилище"
        # Срок не вышел — уборка не трогает.
        assert await org.purge_expired(pool) == 0
        assert await org.apply_action(pool, OWNER, "restore", [fid]) == 1
        assert await tg_cloud.retrieve_file(pool, OWNER, fid) == b"contract"
        await org.apply_action(pool, OWNER, "trash", [fid])
        await pool.execute(
            "UPDATE tg_cloud_files SET trashed_at=now()-interval '31 days' WHERE id=$1", fid)
        keep = await _put(pool, "живой.txt", b"alive")
        assert await org.purge_expired(pool) == 1
        assert await _names(pool, view="trash") == [] and await _names(pool) == ["живой.txt"]
        assert await _used(pool) == 5
        assert await pool.fetchval(
            "SELECT count(*) FROM tg_cloud_blobs WHERE owner_id=$1", OWNER) == tg_cloud.target_replicas()
        assert await tg_cloud.retrieve_file(pool, OWNER, keep) == b"alive"
    _run(scenario)


def test_file_restored_while_the_purge_was_running_survives():
    async def scenario(pool):
        fid = await _put(pool)
        await org.apply_action(pool, OWNER, "trash", [fid])
        seen = await pool.fetchval("SELECT trashed_at FROM tg_cloud_files WHERE id=$1", fid)
        await org.apply_action(pool, OWNER, "restore", [fid])
        assert await tg_cloud.delete_file(pool, OWNER, fid, only_trashed_before=seen) is False
        assert await tg_cloud.retrieve_file(pool, OWNER, fid) == b"data"
        # Вернули и выбросили снова: срок пошёл заново, старый проход не вправе стереть.
        await org.apply_action(pool, OWNER, "trash", [fid])
        assert await tg_cloud.delete_file(pool, OWNER, fid, only_trashed_before=seen) is False
    _run(scenario)


def test_interrupted_erase_is_finished_and_cannot_be_restored():
    async def scenario(pool):
        fid = await _put(pool)
        await org.apply_action(pool, OWNER, "trash", [fid])
        await pool.execute(
            "UPDATE tg_cloud_files SET status='deleting', updated_at=now()-interval '2 hours' "
            "WHERE id=$1", fid)
        assert await org.apply_action(pool, OWNER, "restore", [fid]) == 0
        await tg_cloud.heal_file(pool, OWNER, fid)
        assert (await tg_cloud.get_file(pool, OWNER, fid))["status"] == "deleting"
        assert await org.purge_expired(pool) == 1
        assert await tg_cloud.get_file(pool, OWNER, fid) is None
    _run(scenario)


def test_parallel_deletes_return_the_space_once():
    async def scenario(pool):
        fid, _ = await _put(pool, "a", b"x" * 100), await _put(pool, "b", b"y" * 100)
        done = await asyncio.gather(*(tg_cloud.delete_file(pool, OWNER, fid) for _ in range(4)))
        assert done.count(True) == 1
        assert await _used(pool) == 100
    _run(scenario)


def test_folders_favorites_and_owner_scope():
    async def scenario(pool):
        a, b = await _put(pool, "a", b"1"), await _put(pool, "b", b"2")
        alien = await _put(pool, "чужой", b"3", OTHER)
        docs = await org.create_folder(pool, OWNER, "  Мои   договоры ")
        assert docs["name"] == "Мои договоры"
        with pytest.raises(org.OrganizerError):
            await org.create_folder(pool, OWNER, "Мои договоры")
        second = await org.create_folder(pool, OWNER, "Фото")
        with pytest.raises(org.OrganizerError):
            await org.rename_folder(pool, OWNER, second["id"], "Мои договоры")
        # Чужой файл не едет, чужая папка не принимает и не удаляется.
        assert await org.apply_action(pool, OWNER, "move", [a, alien], folder_id=docs["id"]) == 1
        for work in (org.apply_action(pool, OTHER, "move", [alien], folder_id=docs["id"]),
                     org.delete_folder(pool, OTHER, docs["id"]),
                     org.rename_folder(pool, OTHER, docs["id"], "x"),
                     org.rename_file(pool, OWNER, alien, "x")):
            with pytest.raises(org.OrganizerError) as e:
                await work
            assert e.value.status == 404
        for action in ("trash", "restore", "favorite", "unfavorite"):
            assert await org.apply_action(pool, OWNER, action, [alien]) == 0
        assert await org.apply_action(pool, OWNER, "favorite", [b]) == 1
        assert await _names(pool, folder_id=docs["id"]) == ["a"]
        assert await _names(pool, folder_id=docs["id"], name_query="b") == []
        assert await _names(pool, view="favorites") == ["b"]
        o = await org.overview(pool, OWNER)
        assert (o["files"], o["favorites"], o["trash"]) == (2, 1, 0)
        assert {f["name"]: f["files"] for f in o["folders"]} == {"Мои договоры": 1, "Фото": 0}
        await org.delete_folder(pool, OWNER, docs["id"])
        assert await _names(pool) == ["b", "a"], "удаление папки не должно трогать файлы"
    _run(scenario)


def test_same_bytes_are_not_stored_twice_but_a_broken_copy_is_replaced():
    async def scenario(pool):
        fid = await _put(pool, "смета.xlsx", b"same")
        assert (await org.reuse_existing(pool, OWNER, b"same"))["id"] == fid
        assert await org.reuse_existing(pool, OTHER, b"same") is None
        assert await org.reuse_existing(pool, OWNER, b"new!") is None
        await org.apply_action(pool, OWNER, "trash", [fid])
        back = await org.reuse_existing(pool, OWNER, b"same")
        assert back["restored"] and await _names(pool) == ["смета.xlsx"]
        # Запись есть, а байтов нет: ответ «уже загружено» стоил бы владельцу файла.
        await pool.execute("DELETE FROM tg_cloud_blobs WHERE owner_id=$1", OWNER)
        assert await org.reuse_existing(pool, OWNER, b"same") is None
    _run(scenario)


def test_home_tile_counts_files_without_trash():
    """Плитка искала status='ready', которого облако не ставит, и всегда писала «пусто»."""
    sql = dict(mini_app_catalog._COUNTERS)["cloud"]

    async def scenario(pool):
        await _put(pool, "a", b"12345")
        gone = await _put(pool, "b", b"1")
        await org.apply_action(pool, OWNER, "trash", [gone])
        row = await pool.fetchrow(sql, OWNER)
        assert (row["files"], row["bytes"]) == (1, 5)
    _run(scenario)


def test_routes_end_to_end(monkeypatch):
    key = "123456:synthetic-cloud-organizer"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    base = "/api/miniapp/cloud"

    async def scenario(pool):
        app = web.Application()
        mini_app_cloud.setup_routes(app, pool)
        auth = {"Authorization": "Bearer " + make_token(OWNER, key)}
        async with TestClient(TestServer(app)) as c:
            async def post(path, body, status=200):
                r = await c.post(base + path, json=body, headers=auth)
                assert r.status == status, await r.text()
                return await r.json()

            async def upload(data, folder=None):
                fd = FormData()
                fd.add_field("name", "акт.pdf")
                if folder:
                    fd.add_field("folder_id", str(folder))
                fd.add_field("file", data, filename="акт.pdf")
                r = await c.post(base + "/upload", data=fd, headers=auth)
                assert r.status == 200, await r.text()
                return await r.json()

            for path in ("/folders", "/files/action", "/folders/1", "/folders/1/delete"):
                assert (await c.post(base + path, json={})).status == 401
            folder = (await post("/folders", {"name": "Акты"}))["folder"]["id"]
            first = await upload(b"act", folder)
            again = await upload(b"act")
            assert again["duplicate"] and again["file"]["id"] == first["file"]["id"]
            assert again["file"]["folder_name"] == "Акты" and await _used(pool) == 3
            fid = first["file"]["id"]
            page = await (await c.get(f"{base}/files?folder={folder}", headers=auth)).json()
            assert [f["id"] for f in page["files"]] == [fid]
            for bad in ("?folder=x", "?folder=0", "?view=zzz", f"?folder={2 ** 70}"):
                assert (await c.get(base + "/files" + bad, headers=auth)).status == 400
            assert (await post("/files/action", {"action": "rename", "ids": [fid], "name": "Акт 1"}))["changed"] == 1
            assert (await post("/files/action", {"action": "trash", "ids": [fid, fid]}))["changed"] == 1
            for bad in ({}, {"action": "trash", "ids": []}, {"action": "trash", "ids": ["x"]},
                        {"action": "trash", "ids": [True]}, {"action": "zzz", "ids": [fid]},
                        {"action": "trash", "ids": list(range(1, 300))},
                        {"action": "rename", "ids": [fid], "name": " "}):
                await post("/files/action", bad, 400)
            assert await post("/files/action", {"action": "empty_trash"}) == {"deleted": 1, "left": 0}
            assert await _used(pool) == 0
            # Папку удалили, пока файл грузился: файл сохраняется без папки.
            await post(f"/folders/{folder}/delete", {})
            late = await upload(b"late", folder)
            assert (await tg_cloud.get_file(pool, OWNER, late["file"]["id"]))["folder_id"] is None
    _run(scenario)
