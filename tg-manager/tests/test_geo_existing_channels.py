"""Existing Geo plans are precise references to owner-managed channels."""
from __future__ import annotations

import asyncio
import os

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services.geo_existing_channels import resolve_assignments
from services.geo_selection import catalogue_page
from services.mini_app_auth import make_token

PATH = "/api/miniapp/global_presence"
OWNER = 771613801
OTHER = 771613802
TG = 9007199254741733
DSN = os.getenv("INFRAGRAM_TEST_DSN")


def _body(*ids, label="Сеть"):
    return {"custom_cities": "Прага\n\nБрно", "name_pattern": label, "assignments": [
        {"city_index": idx, "managed_id": str(number)} for idx, number in enumerate(ids)]}


def test_preset_stable_identity_and_nonblank_custom_rows():
    cities = catalogue_page("russia", {"limit": "2"})["cities"]
    ids = [x["city_id"] for x in cities]
    _, _, rows = resolve_assignments({
        "geo_preset": "russia", "preset_cities": ids, "assignments": [
            {"city_id": ids[1], "managed_id": "2"}, {"city_id": ids[0], "managed_id": "1"}],
    })
    assert [a.geo["city_id"] for a in rows] == ids[::-1]
    assert [x.geo["city"] for x in resolve_assignments(_body(7, 9))[2]] == ["Прага", "Брно"]


@pytest.mark.parametrize("value,error", [
    (_body(1, 1), "только один раз"),
    (_body(1), "каждому"),
    (_body(True, 2), "каналы"),
    (_body(1, 2**63), "каналы"),
    (_body(1, 2, 3), "нет в выборе"),
    ({**_body(1, 2), "first_post": "Сообщение"}, "без изменения"),
    ({**_body(1, 2), "asset_type": "group"}, "без изменения"),
])
def test_invalid_or_unsafe_input_is_rejected_before_db(value, error):
    with pytest.raises(ValueError, match=error):
        resolve_assignments(value)


@pytest.mark.skipif(not DSN, reason="нужен живой PostgreSQL")
def test_end_to_end_owner_catalogue_and_exact_once_transaction(monkeypatch):
    from services import mini_app_api

    secret = "123456:synthetic-geo-existing"
    monkeypatch.setenv("BOT_TOKEN", secret)
    session = {"Authorization": f"Bearer {make_token(OWNER, secret)}"}
    outsider = {"Authorization": f"Bearer {make_token(OTHER, secret)}"}

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=5) as pool:
            async def clear():
                for table in ("global_presence_plans", "network_instances", "operation_queue",
                              "managed_channels", "tg_accounts"):
                    await pool.execute(f"DELETE FROM {table} WHERE owner_id=ANY($1::bigint[])", [OWNER, OTHER])
            await clear()
            try:
                acc = await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'test:existing-own','x') RETURNING id", OWNER)
                other = await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'test:existing-other','x') RETURNING id", OTHER)

                async def channel(ordinal, name, own=True, admin=True, blocked=False, replaced=False, group=False):
                    return await pool.fetchval(
                        """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,username,type,
                                                         is_admin,tg_blocked_at,tg_replaced_by)
                            VALUES ($1,$2,$3,$4,$5,$6,$7,CASE WHEN $8 THEN NOW() END,$9)
                            RETURNING id""", OWNER if own else OTHER, acc if own else other,
                        TG + ordinal, name, f"synthetic_{ordinal}" if ordinal != 1 else None,
                        "group" if group else "channel", admin, blocked, TG if replaced else None)

                first = await channel(0, "Архив_Бренд A")
                second = await channel(1, "Закрытый канал")
                foreign = await channel(2, "Чужой канал", own=False)
                blocked = await channel(3, "Заблокированный канал", blocked=True)
                replaced = await channel(4, "Заменённый канал", replaced=True)
                viewer = await channel(5, "Канал без прав", admin=False)
                group = await channel(6, "Группа", group=True)
                linked = await channel(7, "Мой активный проект")
                project = await pool.fetchval(
                    "INSERT INTO network_instances(owner_id,name) VALUES($1,'Проект') RETURNING id", OWNER)
                await pool.execute(
                    "INSERT INTO network_nodes(instance_id,node_type,ref_id,label) VALUES($1,'channel',$2,'Канал')",
                    project, TG + 7)
                app = web.Application()
                mini_app_api.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    listing = PATH + "/existing_channels"
                    creating = PATH + "/from_existing"
                    assert (await client.get(listing)).status == 401
                    page = await (await client.get(listing + "?limit=1", headers=session)).json()
                    assert [v["managed_id"] for v in page["channels"]] == [str(second)]
                    assert page["page"]["has_more"]
                    search = await (await client.get(listing, params={"q": "@synthetic_0"}, headers=session)).json()
                    assert search["channels"] == [{"managed_id": str(first), "channel_id": str(TG),
                                                    "title": "Архив_Бренд A", "username": "synthetic_0"}]
                    for bad in (foreign, blocked, replaced, viewer, group, linked):
                        refused = await client.post(creating, headers=session, json=_body(first, bad))
                        assert refused.status == 409, await refused.text()
                    refused = await client.post(creating, headers=outsider, json=_body(first, second))
                    assert refused.status == 409
                    left, right = await asyncio.gather(*(
                        client.post(creating, headers=session, json=_body(first, second)) for _ in range(2)))
                    assert left.status == right.status == 200, (await left.text(), await right.text())
                    a, b = await left.json(), await right.json()
                    assert a["plan_id"] == b["plan_id"] and a["reused"] is not b["reused"]
                    plan = a["plan_id"]
                    assert (await client.post(creating, headers=session, json=_body(first, second, label="Другая сеть"))).status == 409
                    # Pre-provenance existing plans used role=NULL.
                    await pool.execute("UPDATE global_presence_targets SET role=NULL WHERE plan_id=$1", plan)
                    detail = await client.get(f"{PATH}/{plan}", headers=session)
                    assert detail.status == 200
                    data = await detail.json()
                    assert data["plan"]["status"] == "done"
                    assert all(row["source"] == "existing" for row in data["targets"])
                    from bot.handlers.global_presence import _bulk_counts
                    assert (await _bulk_counts(pool, plan, OWNER))["applicable"] == 0
                    assert {r["planned_name"] for r in data["targets"]} == {"Архив_Бренд A", "Закрытый канал"}
                    assert {r["username"] for r in data["targets"]} == {None, "synthetic_0"}
                    assert {r["result_asset_id_text"] for r in data["targets"]} == {str(TG), str(TG + 1)}
                    assert (await client.get(f"{PATH}/{plan}", headers=outsider)).status == 404
                    assert (await client.post(f"{PATH}/{plan}/launch", headers=session)).status in (400, 409)
                    assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                    assert await pool.fetchval("SELECT count(*) FROM global_presence_plans WHERE owner_id=$1", OWNER) == 1
                    states = await pool.fetch("SELECT result_asset_id,status,retryable FROM global_presence_targets WHERE plan_id=$1", plan)
                    assert {r["result_asset_id"] for r in states} == {TG, TG + 1}
                    assert all(r["status"] == "done" and not r["retryable"] for r in states)
                    assert (await (await client.get(listing, headers=session)).json())["channels"] == []
                    assert await pool.fetchval("SELECT title FROM managed_channels WHERE id=$1", first) == "Архив_Бренд A"
                    common = await channel(8, "Общий кандидат")
                    left_only = await channel(9, "Левый")
                    right_only = await channel(10, "Правый")
                    left, right = await asyncio.gather(
                        client.post(creating, headers=session, json=_body(common, left_only, label="Левая сеть")),
                        client.post(creating, headers=session, json=_body(common, right_only, label="Правая сеть")),
                    )
                    assert sorted((left.status, right.status)) == [200, 409]
                    assert await pool.fetchval("SELECT count(*) FROM global_presence_plans WHERE owner_id=$1", OWNER) == 2
                    assert await pool.fetchval(
                        "SELECT count(*) FROM global_presence_targets t JOIN global_presence_plans p ON p.id=t.plan_id "
                        "WHERE p.owner_id=$1", OWNER) == 4
            finally:
                await clear()

    asyncio.run(scenario())
