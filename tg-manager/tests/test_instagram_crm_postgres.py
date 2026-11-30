"""CRM Instagram через настоящие SQL-транзакции и HTTP, без внешних отправок."""
from __future__ import annotations

import csv
import io
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import instagram as ig
from services import instagram_crm as crm
from services import mini_app_instagram_crm as routes


@pytest.fixture
async def crm_pool(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("Нужна временная PostgreSQL: INFRAGRAM_TEST_DSN")
    schema = "instagram_crm_test_" + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5,
                                    server_settings={"search_path": schema})
    root = Path(__file__).parents[1]
    await pool.execute((root / "schema_v389_instagram.sql").read_text())
    await pool.execute((root / "schema_v391_instagram_crm.sql").read_text())
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "instagram-crm-postgres-test-only")
    try:
        yield pool
    finally:
        await pool.close()
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()


async def _personal(pool, owner=42, username="our.account"):
    return await ig.connect_account(pool, owner, "personal", username)


@pytest.mark.asyncio
async def test_all_filters_are_applied_before_paging_and_counts(crm_pool):
    account = await _personal(crm_pool)
    other = await _personal(crm_pool, owner=43, username="other.account")
    await crm_pool.execute("""INSERT INTO instagram_threads(owner_id,account_id,peer_username,peer_name,stage,tags,unread,followup_at,priority)
        SELECT 42,$1,'person'||n,'Клиент '||n,CASE WHEN n>100 THEN 'proposal' ELSE 'lead' END,
        CASE WHEN n>100 THEN ARRAY['интерес'] ELSE ARRAY[]::text[] END,
        CASE WHEN n>100 THEN 1 ELSE 0 END,now()-interval '1 day','high' FROM generate_series(1,105)n""", account["id"])
    await ig.upsert_contact(crm_pool, 43, other["id"], "foreign")
    page = await crm.list_contacts(crm_pool, 42, account_id=account["id"], stage="proposal", tag="интерес",
                                   unread=True, opted_out=False, overdue=True, priority="high", search="Клиент", limit=2)
    assert page["total"] == 5 and len(page["threads"]) == 2 and page["next_offset"] == 2
    assert page["stats"] == {"total": 5, "unread": 5, "due": 5,
                             "by_stage": {s: 5 if s == "proposal" else 0 for s in ig.STAGES}}
    second = await crm.list_contacts(crm_pool, 42, stage="proposal", offset=2, limit=2)
    assert not ({r["id"] for r in page["threads"]} & {r["id"] for r in second["threads"]})
    assert all(r["owner_id"] == 42 for r in page["threads"] + second["threads"])


@pytest.mark.asyncio
async def test_followup_sql_type_audit_only_real_changes_and_owner_scope(crm_pool):
    account = await _personal(crm_pool)
    contact = await ig.upsert_contact(crm_pool, 42, account["id"], "customer")
    changed = await crm.update_contact(crm_pool, 42, contact["id"], {
        "stage": "proposal", "followup_at": "2026-11-21T12:00:00+03:00", "priority": "high", "note": "Позвонить"})
    assert datetime.fromisoformat(changed["followup_at"]) == datetime(2026, 11, 21, 9, tzinfo=UTC)
    events = await crm.activity(crm_pool, 42, contact["id"], limit=1)
    assert events["next_before_id"] is not None and len(events["activities"]) == 1
    changes = events["activities"][0]["changes"]
    assert set(changes) == {"stage", "followup_at", "priority", "note"}
    count = await crm_pool.fetchval("SELECT count(*) FROM instagram_crm_activity")
    await crm.update_contact(crm_pool, 42, contact["id"], {"note": "Позвонить"})
    await ig.mark_read(crm_pool, 42, contact["id"])
    assert await crm_pool.fetchval("SELECT count(*) FROM instagram_crm_activity") == count
    for action in (crm.update_contact(crm_pool, 43, contact["id"], {"note": "Чужое"}),
                   crm.activity(crm_pool, 43, contact["id"], limit=50)):
        with pytest.raises(ig.InstagramError):
            await action
    with pytest.raises(asyncpg.RaiseError, match="append-only"):
        await crm_pool.execute("UPDATE instagram_crm_activity SET actor_id=99 WHERE thread_id=$1", contact["id"])


@pytest.mark.asyncio
async def test_bulk_counts_exact_selection_and_rolls_back_on_invalid_tag(crm_pool):
    account = await _personal(crm_pool)
    other = await _personal(crm_pool, 43, "other.account")
    a = await ig.upsert_contact(crm_pool, 42, account["id"], "a", stage="lead")
    b = await ig.upsert_contact(crm_pool, 42, account["id"], "b", stage="won")
    foreign = await ig.upsert_contact(crm_pool, 43, other["id"], "foreign")
    result = await crm.bulk_update(crm_pool, 42, [a["id"], b["id"], foreign["id"], 999999], "stage", "won")
    assert (result["updated"], result["unchanged"], result["not_found"]) == (1, 1, 2)
    assert result["ids"] == [a["id"]]
    assert (await ig.get_thread(crm_pool, 43, foreign["id"]))["stage"] == "lead"
    await ig.update_contact(crm_pool, 42, b["id"], tags=[f"tag{i}" for i in range(20)])
    with pytest.raises(ig.InstagramError):
        await crm.bulk_update(crm_pool, 42, [a["id"], b["id"]], "add_tag", "overflow")
    assert (await ig.get_thread(crm_pool, 42, a["id"]))["tags"] == []
    with pytest.raises(ig.InstagramError):
        await crm.bulk_update(crm_pool, 42, [], "optout", True)


@pytest.mark.asyncio
async def test_csv_confirmation_preserves_existing_and_roundtrips_optout(crm_pool):
    account = await _personal(crm_pool)
    existing = await ig.upsert_contact(crm_pool, 42, account["id"], "existing", note="Сохранить", stage="won")
    await ig.update_contact(crm_pool, 42, existing["id"], opted_out=True)
    text = ("username,name,note,stage,account,opted_out,followup_at,priority\n"
            "existing,Подмена,Удалить,lead,our.account,false,,normal\n"
            "new.person,Анна,Позвонить,proposal,our.account,true,2026-11-21T12:00:00+03:00,high\n"
            "NEW.PERSON,Дубликат,,lead,our.account,false,,normal\n")
    preview = await crm.preview_import(crm_pool, 42, account["id"], text)
    assert preview["counts"] == {"new": 1, "existing": 1, "duplicates": 1, "invalid": 0, "total": 3}
    with pytest.raises(ig.InstagramError, match="изменился"):
        await crm.import_contacts(crm_pool, 42, account["id"], text + "another,,,,,,,\n", preview["preview_hash"])
    result = await crm.import_contacts(crm_pool, 42, account["id"], text, preview["preview_hash"])
    assert (result["inserted"], result["existing"], result["duplicates"]) == (1, 1, 1)
    assert (await ig.get_thread(crm_pool, 42, existing["id"]))["note"] == "Сохранить"
    assert (await ig.get_thread(crm_pool, 42, existing["id"]))["opted_out"] is True
    new = (await crm.list_contacts(crm_pool, 42, search="new.person", limit=50))["threads"][0]
    assert new["opted_out"] is True and new["priority"] == "high"
    exported = await crm.export_contacts(crm_pool, 42, thread_ids=[new["id"]])
    parsed = await crm.preview_import(crm_pool, 42, account["id"], exported)
    assert parsed["counts"]["existing"] == 1 and not parsed["errors"]
    assert parsed["rows"][0]["opted_out"] is True
    wrong = await _personal(crm_pool, 42, "another.account")
    with pytest.raises(ig.InstagramError, match="другого аккаунта"):
        await crm.preview_import(crm_pool, 42, wrong["id"], exported)


@pytest.mark.asyncio
async def test_csv_export_is_scoped_formula_safe_and_never_exports_empty_selection_as_all(crm_pool):
    account = await _personal(crm_pool)
    contact = await ig.upsert_contact(crm_pool, 42, account["id"], "customer", name="=IMPORTXML(1)", note="@SUM(1)")
    text = await crm.export_contacts(crm_pool, 42, thread_ids=[contact["id"]])
    rows = list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))
    assert len(rows) == 1 and rows[0]["name"].startswith("'=") and rows[0]["note"].startswith("'@")
    assert len(list(csv.DictReader(io.StringIO((await crm.export_contacts(crm_pool, 43)).lstrip("\ufeff"))))) == 0
    with pytest.raises(ig.InstagramError):
        await crm.export_contacts(crm_pool, 42, thread_ids=[])


@pytest.mark.asyncio
async def test_crm_http_chain_uses_session_owner_and_rejects_rubbish(crm_pool, monkeypatch):
    from services import mini_app_api

    account = await _personal(crm_pool)
    contact = await ig.upsert_contact(crm_pool, 42, account["id"], "customer")
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42 if request.headers.get("Authorization") == "test" else None)
    app = web.Application()
    routes.setup_routes(app, crm_pool)
    async with TestClient(TestServer(app)) as http:
        prefix = "/api/miniapp/instagram/crm/"
        assert (await http.get(prefix + "contacts")).status == 401
        headers = {"Authorization": "test"}
        for body in ([], None, {"thread_id": "9" * 5000, "note": "x"},
                     {"thread_id": contact["id"], "note": "a\x00b"},
                     {"thread_id": contact["id"], "followup_at": "0001-01-01T00:00:00+14:00"}):
            assert (await http.post(prefix + "contact", headers=headers, json=body)).status == 400
        assert (await http.get(prefix + "contacts?offset=" + "9" * 5000, headers=headers)).status == 400
        response = await http.post(prefix + "contact", headers=headers,
                                   json={"thread_id": contact["id"], "followup_at": "2026-11-21T12:00:00+03:00", "priority": "high"})
        assert response.status == 200 and (await response.json())["thread"]["priority"] == "high"
        response = await http.get(prefix + "contacts?priority=high&owner_id=43", headers=headers)
        assert response.status == 200 and (await response.json())["total"] == 1
        response = await http.post(prefix + "bulk", headers=headers, json={"thread_ids": [], "action": "optout", "value": True})
        assert response.status == 400


@pytest.mark.asyncio
async def test_expired_token_is_not_shown_as_reply_capable_in_crm(crm_pool):
    await crm_pool.execute("ALTER TABLE instagram_accounts ADD COLUMN token_expires_at TIMESTAMPTZ")
    account = await crm_pool.fetchrow("""INSERT INTO instagram_accounts(owner_id,kind,username,instagram_id,token_enc,token_expires_at)
        VALUES(42,'professional','business','100','unneeded',$1) RETURNING id""", datetime.now(UTC)-timedelta(hours=1))
    await crm_pool.execute("""INSERT INTO instagram_threads(owner_id,account_id,peer_id,peer_username,last_incoming_at)
        VALUES(42,$1,'200','customer',now())""", account["id"])
    page = await crm.list_contacts(crm_pool, 42, limit=50)
    assert not page["threads"][0]["can_reply"] and "истёк" in page["threads"][0]["reply_reason"]
