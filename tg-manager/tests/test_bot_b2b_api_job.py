"""Bot-to-bot settings use only owned, verified bot tokens and never send messages."""
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from services import bot_api, bot_b2b_settings_job as job, mini_app_api, operation_bus

ATTEMPT = (12, 42, "test-worker", datetime(2026, 1, 1, tzinfo=UTC))


def response(bot_id):
    return {"ok": True, "result": {"is_bot": True, "id": bot_id}}


class Pool:
    def __init__(self):
        self.fetch = AsyncMock(return_value=[{"bot_id": 41, "eligible": 76}, {"bot_id": 42, "eligible": 76}])
        self.fetchrow = AsyncMock(return_value={"token": "fixture-secret", "username": "owned_bot"})
        self.execute = AsyncMock(return_value="UPDATE 1")
        self.fetchval = AsyncMock(return_value=1)


@pytest.mark.asyncio
async def test_request_queues_explicit_ids_even_without_a_fleet_session(monkeypatch):
    from aiohttp import web
    from types import SimpleNamespace

    pool = Pool()
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _: 42)
    submit = AsyncMock(return_value=12)
    monkeypatch.setattr(operation_bus, "submit", submit)
    app = web.Application()
    from services.mini_app_bots import setup_routes
    setup_routes(app, pool)
    handler = next(r.handler for r in app.router.routes()
                   if r.method == "POST" and r.resource.canonical == "/api/miniapp/bots/enable_b2b")
    reply = await handler(SimpleNamespace(json=AsyncMock(return_value={"limit": 2})))
    assert reply.status == 200
    assert submit.await_args.args[2] == "enable_bot_settings_b2b"
    assert submit.await_args.args[3] == {"settings_bot_ids": [41, 42]}
    assert submit.await_args.kwargs["total_items"] == 2
    q, *args = pool.fetch.await_args.args
    assert args == [42, 2, True] and "added_by=$1" in q and "acc_id" not in q


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["success", "wrong_bot", "rate_limit", "stopped", "retokened", "gone", "uncertain"])
async def test_executor_requires_owned_bot_confirmed_attempt_and_bot_api_ack(monkeypatch, mode):
    pool = Pool()
    get_me = response(91 if mode == "wrong_bot" else 41)
    set_result = {"ok": True, "result": True}
    if mode == "rate_limit":
        set_result = {"ok": False, "error_code": 429, "parameters": {"retry_after": 61}}
    if mode == "uncertain":
        set_result = {"ok": True, "result": False}
    if mode in ("stopped", "retokened"):
        pool.fetchval.side_effect = [1, None] if mode == "stopped" else [1, 1, None]
    if mode == "gone":
        pool.fetchrow.return_value = None
    transport = AsyncMock(side_effect=[get_me, set_result])
    monkeypatch.setattr(bot_api, "_call", transport)
    result = await job.run(pool, 12, 42, {"settings_bot_ids": [41]}, attempt=ATTEMPT)
    assert result["ok"] == int(mode == "success")
    assert result["failed"] == int(mode != "success")
    assert "fixture-secret" not in result["summary"]
    if mode == "rate_limit":
        assert "61 с" in result["summary"]
    methods = [c.args[2] for c in transport.await_args_list]
    assert methods == ([] if mode == "gone" else ["getMe", "setMySettings"]
                       if mode in ("success", "rate_limit", "uncertain") else ["getMe"])
    if "setMySettings" in methods:
        assert transport.await_args.kwargs == {"can_communicate_with_bots": True}
    assert any("UPDATE managed_bots" in c.args[0] for c in pool.execute.await_args_list) == (mode == "success")


@pytest.mark.asyncio
async def test_rate_limit_never_advances_to_another_bot(monkeypatch):
    pool = Pool()
    transport = AsyncMock(side_effect=[response(41), {"ok": False, "error_code": 429}])
    monkeypatch.setattr(bot_api, "_call", transport)
    r = await job.run(pool, 12, 42, {"settings_bot_ids": [41, 42]}, attempt=ATTEMPT)
    assert r["failed"] == 2 and pool.fetchrow.await_count == 1


@pytest.mark.asyncio
async def test_real_selection_and_persistence_do_not_require_fleet_session(monkeypatch):
    import os
    from urllib.parse import urlsplit

    import asyncpg

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    owner, other = 95170151, 95170152
    bots = [95170000 + n for n in range(1, 9)]
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        await pool.executemany("""
            INSERT INTO managed_bots(bot_id,token,username,added_by,acc_id,is_active,b2b_enabled,deleted_at)
            VALUES($1,'fixture-sealed-'||$1::bigint::text,'fixture_bot',$2,NULL,$3,$4,$5)
        """, [(b, owner if i != 1 else other, i != 2, i == 3,
               ATTEMPT[3] if i == 4 else None) for i, b in enumerate(bots)])
        saved = await pool.fetchrow("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,started_at,claimed_by)
            VALUES($1,'enable_bot_settings_b2b','running','{}',now(),$2)
            RETURNING id,started_at
        """, owner, ATTEMPT[2])
        dispatch = (saved["id"], owner, ATTEMPT[2], saved["started_at"])
        try:
            selected, total = await job.plan(pool, owner, limit=2, only_disabled=True)
            assert selected == [bots[0], bots[5]]
            assert total == 4
            transport = AsyncMock(side_effect=[response(bots[0]), {"ok": True, "result": True}])
            monkeypatch.setattr(bot_api, "_call", transport)
            monkeypatch.setattr(job, "_PACE_S", 0)
            # Simulate ownership changing after the explicit queue selection.
            await pool.execute("UPDATE managed_bots SET added_by=$2 WHERE bot_id=$1", bots[5], other)
            result = await job.run(pool, saved["id"], owner, {"settings_bot_ids": selected}, attempt=dispatch)
            assert (result["ok"], result["failed"]) == (1, 1)
            assert [c.args[2] for c in transport.await_args_list] == ["getMe", "setMySettings"]
            assert await pool.fetchval("SELECT b2b_enabled FROM managed_bots WHERE bot_id=$1", bots[0])
            assert not await pool.fetchval("SELECT b2b_enabled FROM managed_bots WHERE bot_id=$1", bots[5])
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", saved["id"])
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=ANY($1::bigint[])", bots)
