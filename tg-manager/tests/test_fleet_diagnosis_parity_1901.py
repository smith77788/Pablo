import os
import time
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import flood_engine, mini_app_fleet, resource_selector
from services.mini_app_auth import make_token


@pytest.mark.asyncio
async def test_fleet_diagnostics_respect_owner_scoped_local_pause_until_it_expires(monkeypatch):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN", "")
    if not dsn or urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")
    secret = "1:fixture-fleet-diagnostic"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
        async def add(owner, phone, age):
            return await pool.fetchval("""
              INSERT INTO tg_accounts(owner_id,phone,session_str,acc_status,is_active,trust_score,added_at)
              VALUES ($1,$2,'fixture_session','active',true,.75,now()-$3::int*interval '1 day') RETURNING id
            """, owner, phone, age)
        try:
            old = await add(571901, '+100019010001', 100)
            new = await add(571902, '+100019010002', 0)
            other = await add(571903, '+100019010003', 100)
            monkeypatch.setattr(flood_engine, "_flood_state", {})
            flood_engine.get_account_state(old).cooldown_until = time.monotonic() + 70
            flood_engine.get_account_state(other).cooldown_until = time.monotonic() + 70
            assert await pool.fetchval("SELECT cooldown_until FROM tg_accounts WHERE id=$1", old) is None
            for action in ('join', 'invite'):
                assert not await resource_selector.select_all_active(pool, 571901, include_ids=[old, other], action_type=action)
                assert [r['id'] for r in await resource_selector.select_all_active(pool, 571902, include_ids=[new, other], action_type=action)] == [new]
                assert not await resource_selector.select_all_active(pool, 571902, include_ids=[], action_type=action)
            s = web.Application()
            mini_app_fleet.setup_routes(s, pool)
            async with TestClient(TestServer(s)) as c:
                async def route(owner, *, drill=False):
                    endpoint = '/api/miniapp/fleet/diagnose' + ('/blocked?step=not_cooldown' if drill else '')
                    out = await c.get(endpoint, headers={'Authorization':'Bearer '+make_token(owner, secret)})
                    assert out.status == 200
                    return await out.json()
                assert (await c.get('/api/miniapp/fleet/diagnose')).status == 401
                diagnostic = await route(571901)
                drilldown = await route(571901, drill=True)
                print('selector excludes old local-only pause, accepts new and excludes foreign; diagnosed=', diagnostic['verdict']['key'], drilldown['total'])
                assert diagnostic['funnel']['total'] == 1
                assert diagnostic['funnel']['not_cooldown'] == 0
                assert diagnostic['verdict']['key'] == 'all_cooldown'
                assert [r['id'] for r in drilldown['items']] == [old]
                assert (await route(571902))['verdict']['key'] == 'ok'
                assert (await route(571902, drill=True))['total'] == 0
                # Expiring the synthetic clock must not require modifying/reimporting account.
                flood_engine.get_account_state(old).cooldown_until = time.monotonic() - 1
                assert [r['id'] for r in await resource_selector.select_all_active(pool, 571901, include_ids=[old, other], action_type='join')] == [old]
                assert (await route(571901))['verdict']['key'] == 'ok'
                assert (await route(571901, drill=True))['total'] == 0
                assert await pool.fetchval("SELECT trust_score FROM tg_accounts WHERE id=$1", old) == .75
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [571901, 571902, 571903])
