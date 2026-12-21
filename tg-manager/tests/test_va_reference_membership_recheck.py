"""Private reference membership: only Telegram read-back is proof."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from tests import isolated_migrated_pg
from services import account_manager as am, va_references as vr

migrated_local_dsn = isolated_migrated_pg.migrated_local_dsn

REF = "+FakeTestInvite123"
ACC = {"id": 7, "session_str": "synthetic"}


class Pool:
    def __init__(self, peer=None):
        self.peer = peer
        self.saved = None

    async def fetchrow(self, _query, *args):
        return {"peer_id": self.peer[0], "peer_hash": self.peer[1]} if self.peer else None

    async def execute(self, query, *args):
        assert "owner_id=$1 AND channel_id=$2" in query
        assert args[:3] == (1, 5, REF)
        self.saved = args[3:5]


@pytest.mark.parametrize("signal", ["membership_unconfirmed", "already_member"])
def test_unclear_join_uses_one_readback_not_a_second_join(monkeypatch, signal):
    check = AsyncMock(side_effect=[{"member": False}, {"member": True, "channel_id": 71, "access_hash": 91}])
    join = AsyncMock(return_value={"error": "synthetic uncertain response", signal: True})
    monkeypatch.setattr(am, "resolve_invite_peer", check)
    monkeypatch.setattr(am, "join_channel", join)
    pool = Pool()
    assert asyncio.run(vr._private_peer(pool, 1, 5, REF, ACC)) == (71, 91)
    assert pool.saved == (71, 91)
    assert check.await_count == 2
    join.assert_awaited_once_with("synthetic", REF, _acc=ACC)


def test_manual_recheck_does_not_accept_nonmember_or_cached_peer(monkeypatch):
    monkeypatch.setattr(am, "resolve_invite_peer", AsyncMock(return_value={"member": False, "channel_id": 171}))
    join = AsyncMock(side_effect=AssertionError("manual verification must not join"))
    monkeypatch.setattr(am, "join_channel", join)
    pool = Pool((171, 255))
    with pytest.raises(vr.ReferenceMembershipUnconfirmed):
        asyncio.run(vr._private_peer(pool, 1, 5, REF, ACC, allow_join=False))
    assert pool.saved is None
    join.assert_not_awaited()


@pytest.mark.parametrize("row,want", [
    ({"ref_username": REF, "error": "Telegram не подтвердил вступление: аккаунт не появился в чате."}, True),
    ({"ref_username": REF, "stats": '{"membership_unconfirmed":true}'}, True),
    ({"ref_username": "publicname", "error": "Telegram не подтвердил вступление: аккаунт не появился в чате."}, False),
    ({"ref_username": REF, "error": "Ссылка устарела"}, False),
    ({"ref_username": REF, "status": "ready", "stats": {"membership_unconfirmed": True}}, False),
])
def test_only_recoverable_private_rows_offer_confirmation(row, want):
    data = {"id": 1, "kind": "own", "status": "error", **row}
    assert vr._row_public(data)["membership_unconfirmed"] is want


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [False, True])
async def test_signed_manual_recheck_records_only_real_access(monkeypatch, migrated_local_dsn, confirmed):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import channel_admin as ca, mini_app_api, mini_app_operations, mini_app_va, va_workspace
    from services.mini_app_auth import make_token

    secret = "synthetic-membership-recheck"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    check = AsyncMock(return_value={"member": True, "channel_id": 71, "access_hash": 91}
                      if confirmed else {"member": False})
    read = AsyncMock(return_value={"title": "fixture", "recent": [{"text": "synthetic post"}]})
    join = AsyncMock(side_effect=AssertionError("manual check must not join"))
    monkeypatch.setattr(am, "resolve_invite_peer", check)
    monkeypatch.setattr(am, "read_channel_snapshot", read)
    monkeypatch.setattr(am, "join_channel", join)
    monkeypatch.setattr(ca, "channel_account", AsyncMock(return_value=ACC))
    monkeypatch.setattr(ca, "get_admin", AsyncMock(return_value={"tz_offset": 0}))
    monkeypatch.setattr(ca, "log_event", AsyncMock())
    monkeypatch.setattr(ca, "_default_complete", lambda: AsyncMock(return_value="{}"))

    async def workspace(pool, uid, cid):
        return {"references": await vr.list_refs(pool, uid, cid)}

    monkeypatch.setattr(va_workspace, "load_workspace", workspace)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        rid = await pool.fetchval(
            """INSERT INTO va_reference_channels (owner_id,channel_id,ref_username,status,error,attempted_at)
               VALUES (981,501,$1,'error',$2,now()-interval '45 seconds') RETURNING id""",
            REF, "Telegram не подтвердил вступление: аккаунт не появился в чате.",
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        mini_app_va.setup_routes(app, pool)
        endpoint = f"/api/miniapp/va/references/{rid}/refresh"
        headers = {"Authorization": "Bearer " + make_token(981, secret)}
        foreign = {"Authorization": "Bearer " + make_token(982, secret)}
        async with TestClient(TestServer(app)) as client:
            async with client.post(endpoint, json={"membership_only": True}) as resp:
                assert resp.status == 401
            async with client.post(endpoint, json={"membership_only": True}, headers=foreign) as resp:
                assert resp.status == 404
            check.assert_not_awaited()
            async with client.post(endpoint, json={"membership_only": True}, headers=headers) as resp:
                assert resp.status == 200, await resp.text()
                ref, = (await resp.json())["references"]
            assert ref["status"] == ("ready" if confirmed else "error")
            assert ref["membership_unconfirmed"] is not confirmed
            async with client.post(endpoint, json={"membership_only": True}, headers=headers) as resp:
                assert resp.status == (400 if confirmed else 429)
        check.assert_awaited_once_with("synthetic", REF[1:], _acc=ACC)
        assert read.await_count == int(confirmed)
        if confirmed:
            read.assert_awaited_once_with("synthetic", 71, _acc=ACC, access_hash=91, recent_limit=50)
        assert await pool.fetchval("SELECT peer_id FROM va_reference_channels WHERE id=$1", rid) == (71 if confirmed else None)
        join.assert_not_awaited()
