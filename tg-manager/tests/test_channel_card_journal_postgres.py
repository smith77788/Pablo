"""Owner-signed channel detail with synthetic operation rows on migrated PostgreSQL."""
import json
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_channels, owner_sessions
from services.mini_app_auth import make_token

_SECRET = "100001:synthetic-signature-key-for-channel-card"
_OWNER, _OTHER = 918314, 918315
_A, _B, _C = -9007199254741009, -9007199254741010, -9007199254741011
_PATH = "/api/miniapp/channel/"


def _auth(owner=_OWNER, sid="channel-card"):
    return {"Authorization": "Bearer " + make_token(owner, _SECRET, sid=sid)}


def _app(pool):
    app = web.Application()
    mini_app_channels.setup_routes(app, pool)
    return app


def _signed(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _SECRET)
    monkeypatch.setattr(owner_sessions, "_REVOKED", {"revoked-channel-card"})


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="migrated disposable PostgreSQL required")
async def test_card_journal_is_exact_owned_and_sorted(monkeypatch):
    _signed(monkeypatch)
    conn = await asyncpg.connect(os.environ["INFRAGRAM_TEST_DSN"])
    tx = conn.transaction()
    await tx.start()
    try:
        for oid, channels in ((_OWNER, (_A, _B, _C)), (_OTHER, (_A,))):
            aid = await conn.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
                oid, f"+10000{oid}",
            )
            await conn.executemany(
                "INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type) VALUES($1,$2,$3,$4,$5)",
                [(oid, aid, channel, f"fixture-{oid}-{n}", "channel" if n == 0 else "supergroup")
                 for n, channel in enumerate(channels)],
            )
        start = datetime.now(UTC)
        rows = [
            ("a-post", "mass_publish", {"channel_ids": [_A, _A]}, _OWNER, 0),
            ("both", "mass_publish", {"channel_ids": [_A, _B]}, _OWNER, 1),
            ("b-pin", "pin_last_post", {"channel_ref": _B}, _OWNER, 2),
            ("a-edit", "bulk_chan_exec", {"channel_acc_pairs": [{"channel_id": _A}, {"channel_id": _A}]}, _OWNER, 3),
            ("b-admin", "promote_all_admins", {"channel_id": _B}, _OWNER, 4),
            ("a-replace", "bulk_create_channels", {"replaces_channel_id": _A}, _OWNER, 4),
            ("unknown-type", "contacts_sync", {"channel_ids": [_A], "channel_id": _A}, _OWNER, 5),
            ("sign-mismatch", "mass_publish", {"channel_ids": [-_A]}, _OWNER, 6),
            ("malformed-targets", "bulk_chan_exec", {"channel_acc_pairs": {"channel_id": _A}}, _OWNER, 7),
            ("ambiguous-global", "mass_publish", {"channel_ids": []}, _OWNER, 8),
            ("local-row-id-not-telegram-id", "bulk_post_chans", {"channel_ids": [_A]}, _OWNER, 9),
            ("nested-not-exact", "mass_publish", {"channel_ids": [[_A]]}, _OWNER, 10),
            ("malformed-pair", "bulk_chan_exec", {"channel_acc_pairs": [{"channel_id": [_A]}]}, _OWNER, 11),
            ("old-pin", "pin_last_post", {"channel_ref": str(_B)}, _OWNER, 11),
            ("check", "check_owned_restrictions", {"channel_ids": [_A], "selection_mode": "exact"}, _OWNER, 12),
            ("seo", "bulk_seo_apply", {"channel_ids": [_B]}, _OWNER, 12),
            ("other-owner", "mass_publish", {"channel_ids": [_A]}, _OTHER, 10),
        ]
        await conn.executemany(
            "INSERT INTO operation_queue(label,op_type,params,owner_id,created_at) VALUES($1,$2,$3::jsonb,$4,$5)",
            [(label, op_type, json.dumps(params), oid, start + timedelta(seconds=sec))
             for label, op_type, params, oid, sec in rows],
        )
        async with TestClient(TestServer(_app(conn))) as client:
            async def labels(channel, owner=_OWNER):
                r = await client.get(_PATH + str(channel), headers=_auth(owner))
                assert r.status == 200
                data = await r.json()
                assert data["channel"]["channel_id_text"] == str(channel)
                assert all("params" not in op and "owner_id" not in op for op in data["recent_ops"])
                return [op["label"] for op in data["recent_ops"]]

            denied = await client.get(_PATH + str(_B), headers=_auth(_OTHER))
            assert denied.status == 404
            assert (await client.get(_PATH + str(_B))).status == 401
            assert (await client.get(_PATH + str(_B), headers=_auth(sid="revoked-channel-card"))).status == 401
            assert await labels(_A) == ["check", "a-replace", "a-edit", "both", "a-post"]
            assert await labels(_B) == ["seo", "old-pin", "b-admin", "b-pin", "both"]
            assert await labels(_C) == []
            assert await labels(_A, _OTHER) == ["other-owner"]

            # Same timestamp; use id for ties. Recent unrelated rows cannot
            # consume the preview's eight result slots.
            await conn.execute(
                """INSERT INTO operation_queue(label,op_type,params,owner_id,created_at)
                   SELECT 'scoped-'||n,'mass_publish',jsonb_build_object('channel_ids', ARRAY[$2::bigint]),$1,$3
                   FROM generate_series(1,10) AS n ORDER BY n""",
                _OWNER, _A, start + timedelta(minutes=1),
            )
            await conn.execute(
                """INSERT INTO operation_queue(label,op_type,owner_id,created_at)
                   SELECT 'unrelated','contacts_sync',$1,$2 FROM generate_series(1,20)""",
                _OWNER, start + timedelta(minutes=2),
            )
            assert await labels(_A) == [f"scoped-{n}" for n in range(10, 2, -1)]

            # Explicit preview budget: older attributable rows are not an
            # exhaustive history, and other owners' lists are unaffected.
            await conn.execute(
                """INSERT INTO operation_queue(op_type,owner_id,created_at)
                   SELECT 'contacts_sync',$1,$2 FROM generate_series(1,512)""",
                _OWNER, start + timedelta(minutes=3),
            )
            assert await labels(_A) == []
            assert await labels(_A, _OTHER) == ["other-owner"]
    finally:
        await tx.rollback()
        await conn.close()


@pytest.mark.asyncio
async def test_card_journal_outage_is_not_reported_as_empty(monkeypatch):
    _signed(monkeypatch)
    pool = AsyncMock()
    pool.fetchrow.return_value = {"channel_id": _A, "type": "channel", "member_count": 0}
    async def fetch(query, *_args):
        if "operation_queue" in query:
            raise OSError("fixture sensitive storage exception")
        return []

    pool.fetch.side_effect = fetch
    async with TestClient(TestServer(_app(pool))) as client:
        r = await client.get(_PATH + str(_A), headers=_auth())
        assert r.status == 200
        assert "fixture sensitive" not in await r.text()
        body = await r.json()
        assert body["channel"]["channel_id_text"] == str(_A)
        assert body["recent_ops"] is None
        assert body["member_growth"]["points"] == 0
    pool.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("value, expected", [(None, None), ({}, None), (False, None),
                                            ("0", None), (-1, None), (0, 0), (12, 12)])
async def test_card_publication_count_preserves_unknown(monkeypatch, value, expected):
    _signed(monkeypatch)
    from services import channel_service
    pool = AsyncMock()
    pool.fetchrow.return_value = {"channel_id": _A, "type": "channel", "member_count": 0}
    pool.fetch.return_value = []
    getter = AsyncMock(return_value={"posts_published": value})
    monkeypatch.setattr(channel_service, "get_channel_stats", getter)
    async with TestClient(TestServer(_app(pool))) as client:
        r = await client.get(_PATH + str(_A), headers=_auth())
        assert r.status == 200
        assert (await r.json())["posts_published"] == expected
    getter.assert_awaited_once_with(pool, _A, _OWNER)
    pool.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="migrated disposable PostgreSQL required")
async def test_card_publications_only_confirmed_journal_types(monkeypatch):
    _signed(monkeypatch)
    conn = await asyncpg.connect(os.environ["INFRAGRAM_TEST_DSN"])
    tx = conn.transaction()
    await tx.start()
    try:
        for uid in (_OWNER, _OTHER):
            aid = await conn.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
                uid, f"+10000{uid}",
            )
            await conn.execute(
                "INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type) VALUES($1,$2,$3,'fixture','channel')",
                uid, aid, _A,
            )
        for uid, op_type, target, status in (
            (_OWNER, "mass_publish", _A, "ok"),
            (_OWNER, "quick_post", _A, "ok"),
            (_OWNER, "bulk_post_chans", _A, "ok"),
            (_OWNER, "bulk_chan_exec", _A, "ok"),
            (_OWNER, "pin_last_post", _A, "ok"),
            (_OWNER, "mass_publish", _A, "error"),
            (_OWNER, "mass_publish", _B, "ok"),
            (_OTHER, "mass_publish", _A, "ok"),
        ):
            op = await conn.fetchval("INSERT INTO operation_queue(owner_id,op_type) VALUES($1,$2) RETURNING id", uid, op_type)
            await conn.execute("INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,$2,$3)",
                               op, str(target), status)
        async with TestClient(TestServer(_app(conn))) as client:
            for uid, count in ((_OWNER, 3), (_OTHER, 1)):
                r = await client.get(_PATH + str(_A), headers=_auth(uid))
                assert r.status == 200
                assert (await r.json())["posts_published"] == count
            assert (await client.get(_PATH + str(_A))).status == 401
            assert (await client.get(_PATH + str(_B), headers=_auth())).status == 404
    finally:
        await tx.rollback()
        await conn.close()


@pytest.mark.asyncio
async def test_card_publication_count_failure_is_partial_not_zero(monkeypatch, caplog):
    _signed(monkeypatch)
    pool = AsyncMock()

    async def read(q, *args):
        if "COUNT(*)" in q:
            raise OSError("fixture private journal error")
        if "SELECT title, username, added_at" in q:
            return {"title": "fixture", "username": None, "added_at": None}
        return {"channel_id": _A, "type": "channel", "member_count": 0}

    pool.fetchrow.side_effect = read
    pool.fetch.return_value = []
    async with TestClient(TestServer(_app(pool))) as client:
        result = await client.get(_PATH + str(_A), headers=_auth())
        assert result.status == 200
        assert "fixture private journal error" not in await result.text()
        data = await result.json()
        assert data["channel"]["channel_id_text"] == str(_A)
        assert data["posts_published"] is None
        assert data["recent_ops"] == []
    assert "fixture private journal error" not in caplog.text
    pool.execute.assert_not_awaited()
