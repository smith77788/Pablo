"""Instagram на PostgreSQL: настоящие ограничения схемы, транзакции и дедуп.

INFRAGRAM_TEST_DSN указывает только на временную тестовую БД. Каждый тест
создаёт отдельную схему и удаляет её после завершения.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import instagram as ig
from services import instagram_campaign


@pytest.fixture
async def pool(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("Нужна временная PostgreSQL: INFRAGRAM_TEST_DSN")
    schema = "instagram_test_" + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5,
                                    server_settings={"search_path": schema})
    await pool.execute((Path(__file__).resolve().parents[1] / "schema_v389_instagram.sql").read_text())
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "instagram-postgres-test-only")
    try:
        yield pool
    finally:
        await pool.close()
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()


def _event(account_id="123456", peer_id="654321", mid="mid-first", *, echo=False):
    return {"object": "instagram", "entry": [{"id": account_id, "messaging": [{
        "sender": {"id": account_id if echo else peer_id},
        "recipient": {"id": peer_id if echo else account_id},
        "timestamp": int(datetime.now(UTC).timestamp() * 1000),
        "message": {"mid": mid, "text": "Привет <script>", "is_echo": echo},
    }]}]}


async def _connect(pool, monkeypatch, *, owner=42):
    async def graph(method, path, token, **kwargs):
        if method == "GET" and path == "me":
            return {"user_id": "123456", "username": "our.account"}
        if path.endswith("subscribed_apps"):
            return {"success": True}
        return {"name": "Покупатель", "username": "customer"}

    monkeypatch.setattr(ig, "_graph", graph)
    return await ig.connect_account(pool, owner, "professional", "our.account", "test-token")


@pytest.mark.asyncio
async def test_personal_crm_owner_isolation_and_professional_upgrade(pool, monkeypatch):
    personal = await ig.connect_account(pool, 42, "personal", "our.account")
    contact = await ig.upsert_contact(pool, 42, personal["id"], "customer", name="Иван", note="Заметка")
    assert not contact["can_reply"]
    await ig.update_contact(pool, 42, contact["id"], stage="proposal", tags=["тёплый"], opted_out=True)
    with pytest.raises(ig.InstagramError, match="не найден"):
        await ig.get_thread(pool, 43, contact["id"])
    with pytest.raises(ig.InstagramError):
        await ig.upsert_contact(pool, 43, personal["id"], "intruder")
    with pytest.raises(ig.InstagramError):
        await ig.update_contact(pool, 43, contact["id"], note="чужая правка")
    professional = await _connect(pool, monkeypatch)
    assert professional["id"] == personal["id"]
    assert "token_enc" not in professional
    row = await pool.fetchrow("SELECT * FROM instagram_accounts WHERE id=$1", personal["id"])
    assert row["token_enc"].startswith("ENC:")
    assert "test-token" not in row["token_enc"]
    contact = await ig.get_thread(pool, 42, contact["id"])
    assert contact["stage"] == "proposal" and contact["tags"] == ["тёплый"] and contact["opted_out"]
    with pytest.raises(ig.InstagramError):
        await _connect(pool, monkeypatch, owner=43)


@pytest.mark.asyncio
async def test_webhook_redelivery_echo_and_cross_tenant_routing(pool, monkeypatch):
    account = await _connect(pool, monkeypatch)
    assert await ig.ingest_webhook(pool, _event()) == 1
    assert await ig.ingest_webhook(pool, _event()) == 0
    threads = await ig.list_threads(pool, 42)
    assert len(threads) == 1
    thread = threads[0]
    assert thread["account_id"] == account["id"] and thread["unread"] == 1 and thread["can_reply"]
    assert await ig.list_threads(pool, 43) == []
    incoming_at = thread["last_incoming_at"]
    assert await ig.ingest_webhook(pool, _event(mid="mid-echo", echo=True)) == 1
    thread = await ig.get_thread(pool, 42, thread["id"])
    assert thread["unread"] == 1 and thread["last_incoming_at"] == incoming_at
    assert await ig.ingest_webhook(pool, _event(account_id="999999", mid="other-owner")) == 0
    messages = await ig.list_messages(pool, 42, thread["id"])
    assert len(messages) == 2 and messages[0]["text"] == "Привет <script>"
    assert messages[1]["direction"] == "outgoing"
    await ig.mark_read(pool, 42, thread["id"])
    assert (await ig.get_thread(pool, 42, thread["id"]))["unread"] == 0
    await ig.disconnect_account(pool, 42, account["id"])
    assert not (await ig.get_thread(pool, 42, thread["id"]))["can_reply"]
    assert await ig.ingest_webhook(pool, _event(mid="after-disconnect")) == 0


@pytest.mark.asyncio
async def test_concurrent_reply_claim_sends_once_and_replays_after_window_closes(pool, monkeypatch):
    await _connect(pool, monkeypatch)
    await ig.ingest_webhook(pool, _event())
    thread = (await ig.list_threads(pool, 42))[0]
    entered, release = asyncio.Event(), asyncio.Event()
    requests = []

    async def graph(method, path, token, **kwargs):
        requests.append((method, path, kwargs))
        entered.set()
        await release.wait()
        return {"message_id": "outgoing-123"}

    monkeypatch.setattr(ig, "_graph", graph)
    first = asyncio.create_task(ig.send_reply(pool, 42, thread["id"], "Ответ", "reply-12345"))
    await asyncio.wait_for(entered.wait(), 5)
    second = await ig.send_reply(pool, 42, thread["id"], "Ответ", "reply-12345")
    assert second["status"] == "sending"
    release.set()
    assert (await first)["status"] == "sent"
    assert len(requests) == 1
    await pool.execute("UPDATE instagram_threads SET last_incoming_at=$1 WHERE id=$2",
                       datetime.now(UTC) - timedelta(days=2), thread["id"])
    replay = await ig.send_reply(pool, 42, thread["id"], "Ответ", "reply-12345")
    assert replay["status"] == "sent" and len(requests) == 1
    with pytest.raises(ig.InstagramError):
        await ig.send_reply(pool, 42, thread["id"], "Другой текст", "reply-12345")
    with pytest.raises(ig.InstagramError):
        await ig.send_reply(pool, 42, thread["id"], "Ответ", "reply-different")
    with pytest.raises(ig.InstagramError):
        await ig.send_reply(pool, 43, thread["id"], "Ответ", "reply-12345")


@pytest.mark.asyncio
async def test_uncertain_delivery_never_repeats_remote_send(pool, monkeypatch):
    await _connect(pool, monkeypatch)
    await ig.ingest_webhook(pool, _event())
    thread = (await ig.list_threads(pool, 42))[0]
    calls = []

    async def graph(*args, **kwargs):
        calls.append(args)
        raise ig.InstagramError("Связь прервалась", 502, uncertain=True)

    monkeypatch.setattr(ig, "_graph", graph)
    with pytest.raises(ig.InstagramError) as error:
        await ig.send_reply(pool, 42, thread["id"], "Ответ", "unknown-reply-1")
    assert error.value.uncertain
    replay = await ig.send_reply(pool, 42, thread["id"], "Ответ", "unknown-reply-1")
    assert replay["status"] == "unknown" and len(calls) == 1
    messages = await ig.list_messages(pool, 42, thread["id"])
    assert messages[-1]["status"] == "unknown"


@pytest.mark.asyncio
async def test_verified_incoming_joins_manual_crm_without_resetting_optout(pool, monkeypatch):
    account = await _connect(pool, monkeypatch)
    contact = await ig.upsert_contact(pool, 42, account["id"], "customer", name="Наше имя", note="Важная заметка")
    await ig.update_contact(pool, 42, contact["id"], stage="negotiation", tags=["vip"], opted_out=True)
    assert await ig.ingest_webhook(pool, _event()) == 1
    threads = await ig.list_threads(pool, 42)
    assert len(threads) == 1 and threads[0]["id"] == contact["id"]
    thread = threads[0]
    assert thread["peer_id"] == "654321" and thread["peer_username"] == "customer"
    assert thread["peer_name"] == "Наше имя" and thread["note"] == "Важная заметка"
    assert thread["stage"] == "negotiation" and thread["tags"] == ["vip"] and thread["opted_out"]
    assert not thread["can_reply"]


@pytest.mark.asyncio
async def test_echo_committing_during_send_finalization_is_reconciled(pool, monkeypatch):
    await _connect(pool, monkeypatch)
    await ig.ingest_webhook(pool, _event())
    thread = (await ig.list_threads(pool, 42))[0]
    entered, release = asyncio.Event(), asyncio.Event()

    async def graph(*args, **kwargs):
        entered.set()
        await release.wait()
        return {"message_id": "racing-echo"}

    monkeypatch.setattr(ig, "_graph", graph)
    task = asyncio.create_task(ig.send_reply(pool, 42, thread["id"], "Ответ", "reply-echo-race"))
    await asyncio.wait_for(entered.wait(), 5)
    try:
        async with pool.acquire() as conn, conn.transaction():
            # Вебхук уже взял карточку, но echo ещё не виден финализатору.
            await conn.execute("SELECT id FROM instagram_threads WHERE id=$1 FOR UPDATE", thread["id"])
            await conn.execute("""INSERT INTO instagram_messages
                (owner_id,thread_id,remote_id,direction,text_enc,status)
                VALUES (42,$1,'racing-echo','outgoing',$2,'sent')""", thread["id"], ig.encrypt_token("Ответ"))
            release.set()
            await asyncio.sleep(0.05)
            assert not task.done(), "Финализация должна дождаться транзакции echo"
        sent = await asyncio.wait_for(task, 5)
        assert sent["status"] == "sent"
        messages = await ig.list_messages(pool, 42, thread["id"])
        assert len(messages) == 2
        assert messages[-1]["request_id"] == "reply-echo-race"
        assert messages[-1]["remote_id"] == "racing-echo"
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_campaign_real_sql_journal_progress_and_repeat(pool, monkeypatch):
    from services import op_worker

    await _connect(pool, monkeypatch)
    await ig.ingest_webhook(pool, _event(peer_id="654321", mid="campaign-in-1"))
    await ig.ingest_webhook(pool, _event(peer_id="654322", mid="campaign-in-2"))
    threads = await ig.list_threads(pool, 42)
    await pool.execute("""CREATE TABLE operation_queue
        (id INT PRIMARY KEY,owner_id BIGINT NOT NULL,status TEXT,done_items INT DEFAULT 0);
        INSERT INTO operation_queue(id,owner_id,status) VALUES (77,42,'running');
        CREATE TABLE operation_log(id SERIAL PRIMARY KEY,op_id INT NOT NULL REFERENCES operation_queue(id),
        step_num INT NOT NULL,target TEXT,status TEXT,message TEXT,outcome TEXT,created_at TIMESTAMPTZ DEFAULT now());""")
    sends = []

    async def graph(method, path, token, **kwargs):
        sends.append(kwargs["data"]["recipient"]["id"])
        return {"message_id": "campaign-out-" + str(len(sends))}

    async def no_pause(*args):
        return None

    monkeypatch.setattr(ig, "_graph", graph)
    monkeypatch.setattr(op_worker, "_pause_watching_for_cancel", no_pause)
    params = {"thread_ids": [t["id"] for t in threads], "text": "Ваш заказ готов", "request_id": "campaign-request-1"}
    first = await instagram_campaign.execute_campaign(pool, None, 77, 42, params)
    assert first["ok"] == 2 and first["failed"] == 0 and first["total"] == 2
    assert await pool.fetchval("SELECT done_items FROM operation_queue WHERE id=77") == 2
    logs = await pool.fetch("SELECT * FROM operation_log ORDER BY step_num")
    assert len(logs) == 2 and all(row["status"] == "ok" for row in logs)
    second = await instagram_campaign.execute_campaign(pool, None, 77, 42, params)
    assert second["ok"] == 2 and len(sends) == 2
    assert await pool.fetchval("SELECT count(*) FROM operation_log") == 2


@pytest.mark.asyncio
async def test_message_http_pages_use_timestamp_and_id_without_loss_or_foreign_cursor(pool, monkeypatch):
    from services import mini_app_api, mini_app_instagram

    account = await ig.connect_account(pool, 42, "personal", "our.account")
    thread = await ig.upsert_contact(pool, 42, account["id"], "customer")
    foreign_account = await ig.connect_account(pool, 43, "personal", "foreign.account")
    foreign_thread = await ig.upsert_contact(pool, 43, foreign_account["id"], "foreign.customer")
    # Порядок вставки намеренно расходится со временем; каждая группа имеет
    # одинаковые created_at, чтобы курсор обязан был учитывать также id.
    await pool.execute("""INSERT INTO instagram_messages
        (owner_id,thread_id,direction,text_enc,status,created_at)
        SELECT 42,$1,'incoming',$2,'received',
        TIMESTAMPTZ '2026-01-01 00:00:00+00' + (n % 17) * INTERVAL '1 minute'
        FROM generate_series(1,205) AS n""", thread["id"], ig.encrypt_token("Страница истории"))
    foreign_id = await pool.fetchval("""INSERT INTO instagram_messages
        (owner_id,thread_id,direction,text_enc,status)
        VALUES (43,$1,'incoming',$2,'received') RETURNING id""",
                                   foreign_thread["id"], ig.encrypt_token("Чужое сообщение"))
    expected = [row["id"] for row in await pool.fetch(
        "SELECT id FROM instagram_messages WHERE owner_id=42 AND thread_id=$1 ORDER BY created_at,id", thread["id"])]
    assert expected != sorted(expected)
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42)
    app = web.Application()
    mini_app_instagram.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        path = "/api/miniapp/instagram/messages?thread_id=" + str(thread["id"])
        response = await client.get(path)
        assert response.status == 200
        first = await response.json()
        assert first["total"] == 205 and len(first["messages"]) == 200
        assert [message["id"] for message in first["messages"]] == expected[5:]
        assert first["next_before_id"] == expected[5]
        response = await client.get(path + "&before_id=" + str(first["next_before_id"]))
        assert response.status == 200
        older = await response.json()
        assert older["total"] == 205 and len(older["messages"]) == 5
        assert [message["id"] for message in older["messages"]] == expected[:5]
        assert older["next_before_id"] is None
        combined = older["messages"] + first["messages"]
        assert len({message["id"] for message in combined}) == 205
        assert all(message["text"] == "Страница истории" for message in combined)
        response = await client.get(path + "&before_id=" + str(foreign_id))
        assert response.status == 200
        foreign_cursor = await response.json()
        assert foreign_cursor["messages"] == [] and foreign_cursor["next_before_id"] is None
        assert (await client.get("/api/miniapp/instagram/messages?thread_id=" + str(foreign_thread["id"]))).status == 404
