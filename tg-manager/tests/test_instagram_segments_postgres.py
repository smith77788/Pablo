"""Живые сегменты: SQL-пагинация, изоляция владельцев, квота и HTTP."""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import instagram as ig
from services import instagram_crm as crm
from services import mini_app_instagram_crm as routes


@pytest.fixture
async def segment_pool(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("Нужна временная PostgreSQL: INFRAGRAM_TEST_DSN")
    schema = "instagram_segment_test_" + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5,
                                    server_settings={"search_path": schema})
    root = Path(__file__).parents[1]
    for migration in ("schema_v389_instagram.sql", "schema_v391_instagram_crm.sql", "schema_v394_instagram_segments.sql"):
        await pool.execute((root / migration).read_text())
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "instagram-segment-test-only")
    try:
        yield pool
    finally:
        await pool.close()
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()


async def _account(pool, owner=42, name="ours"):
    return await ig.connect_account(pool, owner, "personal", name)


@pytest.mark.asyncio
async def test_dynamic_segment_counts_and_filters_precede_paging(segment_pool):
    account = await _account(segment_pool)
    segment = await crm.save_segment(segment_pool, 42, "Непрочитанные лиды", {
        "account_id": account["id"], "stage": "lead", "unread": "true", "opted_out": False,
        "tag": "интерес", "priority": "high", "search": "Клиент", "overdue": True})
    assert segment["count"] == 0
    await segment_pool.execute("""INSERT INTO instagram_threads
        (owner_id,account_id,peer_username,peer_name,stage,tags,unread,priority,followup_at)
        SELECT 42,$1,'person'||n,'Клиент '||n,
            CASE WHEN n>100 THEN 'lead' ELSE 'won' END,
            ARRAY['интерес'],1,'high',now()-interval '1 hour' FROM generate_series(1,160)n""", account["id"])
    listed = await crm.list_segments(segment_pool, 42)
    assert listed[0]["count"] == 60
    first = await crm.segment_contacts(segment_pool, 42, segment["id"], limit=50)
    second = await crm.segment_contacts(segment_pool, 42, segment["id"], offset=50, limit=50)
    assert first["total"] == second["total"] == 60
    assert first["next_offset"] == 50 and second["next_offset"] is None
    ids = [r["id"] for r in first["threads"] + second["threads"]]
    assert len(ids) == len(set(ids)) == 60 and second["segment"]["count"] == 60
    await crm.update_contact(segment_pool, 42, ids[0], {"opted_out": True})
    assert (await crm.list_segments(segment_pool, 42))[0]["count"] == 59
    await crm.update_contact(segment_pool, 42, ids[1], {"followup_at": "2099-01-01T00:00:00Z"})
    assert (await crm.segment_contacts(segment_pool, 42, segment["id"], limit=50))["total"] == 58


@pytest.mark.asyncio
async def test_segments_crud_is_owner_scoped_and_names_are_case_insensitive(segment_pool):
    await _account(segment_pool)
    segment = await crm.save_segment(segment_pool, 42, " Тёплые ", {"stage": "lead"})
    assert segment["name"] == "Тёплые"
    with pytest.raises(ig.InstagramError) as error:
        await crm.save_segment(segment_pool, 42, "ТЁПЛЫЕ", {})
    assert error.value.status == 409
    other = await crm.save_segment(segment_pool, 43, "ТЁПЛЫЕ", {})
    assert len(await crm.list_segments(segment_pool, 42)) == 1
    for operation in (crm.segment_contacts(segment_pool, 43, segment["id"], limit=50),
                      crm.save_segment(segment_pool, 43, "Подмена", {}, segment_id=segment["id"]),
                      crm.delete_segment(segment_pool, 43, segment["id"])):
        with pytest.raises(ig.InstagramError) as error:
            await operation
        assert error.value.status == 404
    changed = await crm.save_segment(segment_pool, 42, "Новые", {"unread": "false"}, segment_id=segment["id"])
    assert changed["filters"] == {"unread": False} and changed["id"] == segment["id"]
    assert await crm.delete_segment(segment_pool, 42, segment["id"])
    assert await crm.list_segments(segment_pool, 42) == []
    assert (await crm.list_segments(segment_pool, 43))[0]["id"] == other["id"]


@pytest.mark.asyncio
async def test_foreign_accounts_are_not_stored_and_disconnected_own_account_is_readable(segment_pool):
    own = await _account(segment_pool)
    foreign = await _account(segment_pool, 43, "foreign")
    await ig.upsert_contact(segment_pool, 42, own["id"], "customer")
    with pytest.raises(ig.InstagramError) as error:
        await crm.save_segment(segment_pool, 42, "Чужой", {"account_id": foreign["id"]})
    assert error.value.status == 404 and await crm.list_segments(segment_pool, 42) == []
    segment = await crm.save_segment(segment_pool, 42, "Свои", {"account_id": own["id"]})
    await ig.disconnect_account(segment_pool, 42, own["id"])
    view = (await crm.list_segments(segment_pool, 42))[0]
    assert view["available"] is True and view["account_active"] is False and view["count"] == 1
    assert "отключён" in view["notice"]
    contacts = await crm.segment_contacts(segment_pool, 42, segment["id"], limit=50)
    assert not contacts["threads"][0]["can_reply"]
    # Даже повреждённая строка не превращает чужой account_id в доступ.
    await segment_pool.execute("UPDATE instagram_contact_segments SET filters=$2::jsonb WHERE id=$1",
                               segment["id"], json.dumps({"account_id": foreign["id"]}))
    blocked = (await crm.list_segments(segment_pool, 42))[0]
    assert not blocked["available"] and blocked["count"] == 0 and blocked["filters"] == {}
    with pytest.raises(ig.InstagramError) as error:
        await crm.segment_contacts(segment_pool, 42, segment["id"], limit=50)
    assert error.value.status == 409


@pytest.mark.asyncio
async def test_concurrent_creation_cannot_bypass_segment_quota(segment_pool):
    await segment_pool.execute("""INSERT INTO instagram_contact_segments(owner_id,name,filters)
        SELECT 42,'Сегмент '||n,'{}'::jsonb FROM generate_series(1,99)n""")
    outcomes = await asyncio.gather(
        crm.save_segment(segment_pool, 42, "Новый A", {}),
        crm.save_segment(segment_pool, 42, "Новый B", {}), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in outcomes) == 1
    failure = next(result for result in outcomes if isinstance(result, ig.InstagramError))
    assert failure.status == 409
    assert await segment_pool.fetchval("SELECT count(*) FROM instagram_contact_segments WHERE owner_id=42") == 100
    assert len(await crm.list_segments(segment_pool, 42)) == 100


@pytest.mark.asyncio
async def test_http_segment_selection_is_read_only_and_uses_session_owner(segment_pool, monkeypatch):
    from services import mini_app_api

    account = await _account(segment_pool)
    await ig.upsert_contact(segment_pool, 42, account["id"], "customer", tags=["интерес"])
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42 if request.headers.get("Authorization") == "test" else None)
    app = web.Application()
    routes.setup_routes(app, segment_pool)
    headers = {"Authorization": "test"}
    async with TestClient(TestServer(app)) as http:
        path = "/api/miniapp/instagram/crm/segments"
        assert (await http.get(path)).status == 401
        response = await http.post(path, headers=headers, json={"name": "Интерес", "filters": {"tag": "интерес"}, "owner_id": 43})
        assert response.status == 200
        saved = (await response.json())["segment"]
        assert saved["count"] == 1 and saved["filters"] == {"tag": "интерес"}
        response = await http.get(path + "/contacts?segment_id=" + str(saved["id"]) + "&limit=1&owner_id=43", headers=headers)
        data = await response.json()
        assert response.status == 200 and data["total"] == 1 and len(data["threads"]) == 1
        assert await segment_pool.fetchval("SELECT count(*) FROM instagram_messages WHERE direction='outgoing'") == 0
        assert await segment_pool.fetchval("SELECT count(*) FROM instagram_threads WHERE opted_out") == 0
        assert (await http.post(path, headers=headers, json={"name": "Некорректный", "filters": {"where": "1=1"}})).status == 400
        assert (await http.post(path + "/delete", headers=headers, json={"segment_id": saved["id"]})).status == 200
        assert (await http.get(path, headers=headers)).status == 200
