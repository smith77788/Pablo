"""«Держать в сети» на настоящей базе: колонки, запись режимов, выбор флота.

Что держим:
  • режимы пишутся только своим аккаунтам, пустой выбор снимает состояние;
  • «весь флот», пул и проект не берут мёртвые и чужие аккаунты;
  • держатель читает включённые аккаунты и пишет состояние и причину;
  • массовая дверь мини-аппа (op=keep_online) пишет режимы всему срезу.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

OWNER = 880761
OTHER = 880762


async def _pool():
    import asyncpg
    return await asyncpg.create_pool(DSN, min_size=1, max_size=4)


async def _seed(pool) -> dict[str, int]:
    await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
    ids = {}
    for name, owner, status, acc_pool, project in (
        ("a", OWNER, "active", "eu", "Шоп"),
        ("b", OWNER, "active", "eu", None),
        ("dead", OWNER, "banned", "eu", "Шоп"),
        ("c", OWNER, "active", None, "Шоп"),
        ("foreign", OTHER, "active", "eu", "Шоп"),
    ):
        ids[name] = await pool.fetchval(
            "INSERT INTO tg_accounts (owner_id, phone, session_str, acc_status, pool, project) "
            "VALUES ($1, $2, 'sess', $3, $4, $5) RETURNING id",
            owner, f"+7999{owner % 1000:03d}{len(ids):04d}", status, acc_pool, project)
    return ids


def test_modes_scope_and_keeper_state_on_real_tables():
    from services import keep_online as ko

    async def go():
        pool = await _pool()
        try:
            ids = await _seed(pool)
            assert await ko.resolve_scope(pool, OWNER, "pool", "eu") == sorted([ids["a"], ids["b"]])
            assert await ko.resolve_scope(pool, OWNER, "project", "Шоп") == sorted([ids["a"], ids["c"]])
            everyone = await ko.resolve_scope(pool, OWNER, "all")
            assert ids["dead"] not in everyone and ids["foreign"] not in everyone

            g = await ko.groups(pool, OWNER)
            assert {"name": "eu", "count": 3} in g["pools"]
            assert {"name": "Шоп", "count": 3} in g["projects"]

            # Чужой аккаунт в списке не пишется.
            n = await ko.set_modes(pool, OWNER, [ids["a"], ids["foreign"]], ["day", "mixed"])
            assert n == 1
            row = await pool.fetchrow("SELECT * FROM tg_accounts WHERE id=$1", ids["a"])
            assert list(row["keep_online_modes"]) == ["day", "mixed"]
            assert list((await pool.fetchrow(
                "SELECT keep_online_modes FROM tg_accounts WHERE id=$1", ids["foreign"]))[0]) == []

            keeper = ko.Keeper(pool)
            await keeper.refresh()
            assert ids["a"] in keeper.rows and ids["b"] not in keeper.rows
            a = keeper.accs.setdefault(ids["a"], ko._Acc(ids["a"], OWNER))
            a.state, a.note = "paused", "флуд-пауза Telegram"
            await keeper._persist()
            row = await pool.fetchrow("SELECT * FROM tg_accounts WHERE id=$1", ids["a"])
            assert row["keep_online_state"] == "paused" and row["keep_online_note"] == "флуд-пауза Telegram"
            assert ko.describe(row)["state_title"] == "⏸ На паузе"

            # Выключили — состояние снято, держатель аккаунт больше не читает.
            await ko.set_modes(pool, OWNER, [ids["a"]], [])
            row = await pool.fetchrow("SELECT * FROM tg_accounts WHERE id=$1", ids["a"])
            assert row["keep_online_state"] is None and row["keep_online_note"] is None
            await keeper.refresh()
            assert ids["a"] not in keeper.rows
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
            await pool.close()

    asyncio.run(go())


def test_mass_door_sets_modes_for_selected_and_for_the_whole_slice(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import services.mini_app_accounts as acc_routes
    import services.mini_app_api as api

    monkeypatch.setattr(api, "_get_uid", lambda request: OWNER)
    monkeypatch.setattr(acc_routes, "_get_uid", lambda request: OWNER, raising=False)

    async def go():
        pool = await _pool()
        try:
            ids = await _seed(pool)
            app = web.Application()
            acc_routes.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as c:
                r = await c.post("/api/miniapp/accounts/mass", json={
                    "op": "keep_online", "modes": ["evening"],
                    "account_ids": [ids["a"], ids["foreign"]]})
                body = await r.json()
                assert r.status == 200 and body["count"] == 1, body
                r = await c.post("/api/miniapp/accounts/mass", json={
                    "op": "keep_online", "modes": ["always"], "select_all_filtered": True,
                    "filter": "all", "pool": "eu"})
                body = await r.json()
                assert r.status == 200, body
                bad = await c.post("/api/miniapp/accounts/mass", json={
                    "op": "keep_online", "modes": ["night"], "account_ids": [ids["a"]]})
                assert bad.status == 400
            rows = {r["id"]: list(r["keep_online_modes"]) for r in await pool.fetch(
                "SELECT id, keep_online_modes FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                [OWNER, OTHER])}
            assert rows[ids["a"]] == ["always"] and rows[ids["b"]] == ["always"]
            assert rows[ids["c"]] == [] and rows[ids["foreign"]] == []
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
            await pool.close()

    asyncio.run(go())
