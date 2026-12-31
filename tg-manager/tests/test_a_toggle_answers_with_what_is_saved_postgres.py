"""Тумблер аккаунта на НАСТОЯЩЕМ Postgres: ответ равен тому, что в базе.

Живая база нужна: проверяем, что исчезнувшая строка даёт честный отказ, а не
нарисованное состояние, и что ответ совпадает с сохранённым значением.
ДАННЫЕ СИНТЕТИЧЕСКИЕ.

Замыслы 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_031
ROUTE = "/api/miniapp/account/{acc_id}/toggle"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _call(handler, acc_id: int) -> dict:
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request(
        "POST", f"/api/miniapp/account/{acc_id}/toggle",
        match_info={"acc_id": str(acc_id)})
    resp = await handler(req)
    body = json.loads(resp.body) if resp.body else {}
    return {"status": resp.status, **body}


async def _handler(pool):
    from aiohttp import web
    from services import mini_app_accounts
    app = web.Application()
    mini_app_accounts.setup_routes(app, pool)
    return next(r.handler for r in app.router.routes()
                if getattr(r.resource, "canonical", "") == ROUTE)


def test_otvet_sovpadaet_s_sokhranennym(monkeypatch):
    import asyncpg
    from services import mini_app_api
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", _ME)
            acc = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active)"
                " VALUES($1,'+79990000001','ENC:sintet',TRUE) RETURNING id", _ME)
            handler = await _handler(pool)
            first = await _call(handler, acc)
            saved = await pool.fetchval(
                "SELECT is_active FROM tg_accounts WHERE id=$1", acc)
            second = await _call(handler, acc)
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", _ME)
            return first, saved, second
        finally:
            await pool.close()

    first, saved, second = _run(go())
    assert first["status"] == 200 and first["is_active"] is False, first
    assert saved is False, "в базе лежит не то, что ответили экрану"
    assert second["is_active"] is True, second


class _DeletingPool:
    """Пул, который удаляет аккаунт СРАЗУ ПОСЛЕ записи.

    Так выглядит настоящая гонка: владелец проверен, UPDATE ушёл, а строку в
    этот момент удалили в соседней вкладке. Без перечитывания ручка ответит
    «ok» и новое положение переключателя, которого в базе никогда не было.
    """

    def __init__(self, pool, acc_id: int):
        self._pool, self._acc = pool, acc_id

    def __getattr__(self, name):
        return getattr(self._pool, name)

    async def execute(self, sql, *args, **kw):
        out = await self._pool.execute(sql, *args, **kw)
        if "UPDATE tg_accounts" in sql:
            await self._pool.execute("DELETE FROM tg_accounts WHERE id=$1", self._acc)
        return out


def test_udalenie_vo_vremya_zapisi_ne_daet_lozhnogo_sostoyaniya(monkeypatch):
    import asyncpg
    from services import mini_app_api
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", _ME)
            acc = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active)"
                " VALUES($1,'+79990000002','ENC:sintet',TRUE) RETURNING id", _ME)
            handler = await _handler(_DeletingPool(pool, acc))
            res = await _call(handler, acc)
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", _ME)
            return res
        finally:
            await pool.close()

    res = _run(go())
    assert res["status"] == 404, (
        "аккаунт исчез во время записи, а ручка ответила состоянием: %r" % (res,))
    assert "is_active" not in res


def test_ischeznuvshii_akkaunt_daet_otkaz_a_ne_sostoyanie(monkeypatch):
    import asyncpg
    from services import mini_app_api
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", _ME)
            handler = await _handler(pool)
            return await _call(handler, 987_654_321)
        finally:
            await pool.close()

    res = _run(go())
    assert res["status"] == 404, res
    assert "is_active" not in res, (
        "на несуществующий аккаунт нельзя отвечать состоянием")
