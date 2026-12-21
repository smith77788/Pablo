"""An explicit publication opt-out cannot send content to an AI or to Telegram."""
from datetime import datetime, timedelta, timezone
from random import Random
from unittest.mock import AsyncMock

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("scheduled", [False, True])
async def test_zero_ai_does_not_publish_or_claim_new_schedule_slots(
        migrated_local_dsn, monkeypatch, scheduled):
    from services import account_manager, ai_gateway, resource_farm_ops as ops, tg_scheduled

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    monkeypatch.setattr(ops, "_now", lambda: now)
    ai = AsyncMock(return_value="Синтетическая генерация, которой не должно быть при выключенном ИИ.")
    post = AsyncMock(return_value={"msg_id": 111})
    send = AsyncMock(return_value={"outcome": "ok", "sent": []})
    monkeypatch.setattr(ai_gateway, "complete", ai)
    monkeypatch.setattr(account_manager, "post_to_channel", post)
    monkeypatch.setattr(tg_scheduled, "schedule_posts", send)

    owner, rng, acc = 990412, Random(1), {"session_str": "synthetic"}
    profile = {"ai_share": 0, "templates": [], "schedule_days": 3 if scheduled else 0, "preset": "medium"}
    conn = await asyncpg.connect(migrated_local_dsn)
    try:
        row = await conn.fetchrow(
            """INSERT INTO farm_resources(owner_id,kind,status,title,tg_id,access_hash,created_at,next_post_at)
               VALUES ($1,'channel','warming','Синтетический канал',700007,11,$2,$3) RETURNING *""",
            owner, now - timedelta(days=3), now - timedelta(minutes=1))
        rid = row["id"]
        old = confirmed = None
        if scheduled:
            old = await conn.fetchval(
                """INSERT INTO farm_post_log(owner_id,resource_id,slot_at,scheduled,text_head)
                   VALUES ($1,$2,$3,TRUE,'Неопределённый старый слот') RETURNING id""",
                owner, rid, now + timedelta(hours=1))
            confirmed = await conn.fetchval(
                """INSERT INTO farm_post_log(owner_id,resource_id,slot_at,posted_at,scheduled,ok,scheduled_msg_id)
                   VALUES ($1,$2,$3,$3,TRUE,TRUE,456) RETURNING id""",
                owner, rid, now + timedelta(hours=2))
        run = ops._schedule_ahead if scheduled else ops._post_one
        result = await run(conn, owner, acc, dict(row), profile, rng)
        ai.assert_not_awaited()
        post.assert_not_awaited()
        send.assert_not_awaited()
        assert result == "notext"
        assert await conn.fetchval("SELECT posts_total FROM farm_resources WHERE id=$1", rid) == 0
        rows = await conn.fetch("SELECT id,ok,text_head,error FROM farm_post_log WHERE resource_id=$1", rid)
        if scheduled:
            assert {tuple(x) for x in rows} == {
                (old, None, "Неопределённый старый слот", None), (confirmed, True, None, None)}
            assert await conn.fetchval("SELECT scheduled_msg_id FROM farm_post_log WHERE id=$1", confirmed) == 456
        else:
            assert len(rows) == 1
            assert rows[0]["ok"] is False and rows[0]["text_head"] is None
            assert "ИИ отключён, заготовок нет" in rows[0]["error"]
        assert await conn.fetchval("SELECT next_post_at > now() FROM farm_resources WHERE id=$1", rid)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_zero_ai_host_bot_remains_a_check_not_a_post(migrated_local_dsn, monkeypatch):
    from services import ai_gateway, resource_farm_ops as ops, resource_farm_tg, token_vault

    ai = AsyncMock(return_value="Синтетический текст, не отправлять." * 3)
    posting = AsyncMock(return_value={"outcome": "ok", "msg_id": 111})
    heartbeat = AsyncMock(return_value={"outcome": "ok"})
    monkeypatch.setattr(ai_gateway, "complete", ai)
    monkeypatch.setattr(resource_farm_tg, "bot_post", posting)
    monkeypatch.setattr(resource_farm_tg, "bot_alive", heartbeat)
    monkeypatch.setattr(token_vault, "decrypt_token", lambda _: "synthetic")
    monkeypatch.setattr(ops, "_maintain", AsyncMock())
    monkeypatch.setattr(ops.asyncio, "sleep", AsyncMock())
    conn = await asyncpg.connect(migrated_local_dsn)
    owner = 990413
    try:
        pid = await conn.fetchval(
            "INSERT INTO farm_profiles(owner_id,name,ai_share) VALUES($1,'Исходный профиль',0) RETURNING id", owner)
        host = await conn.fetchval(
            """INSERT INTO farm_resources(owner_id,kind,status,title,tg_id,next_post_at)
               VALUES($1,'channel','warming','Синтетический канал',700006,now()+interval '1 day') RETURNING id""", owner)
        bot = await conn.fetchval(
            """INSERT INTO farm_resources(owner_id,kind,status,title,tg_id,profile_id,host_resource_id,
                                          bot_token_enc,next_post_at)
               VALUES($1,'bot','warming','Синтетический бот',700005,$2,$3,'synthetic',
                      now()-interval '1 minute') RETURNING id""", owner, pid, host)
        op = await conn.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params) VALUES($1,'farm_tend','running','{}') RETURNING id", owner)
        result = await ops.exec_tend(conn, None, op, owner, {})
        ai.assert_not_awaited()
        posting.assert_not_awaited()
        heartbeat.assert_awaited_once_with("synthetic")
        assert result["bot_posts"] == 0 and result["bot_checks"] == 1
        assert result["ok"] == 1 and "проверок ботов: 1" in result["summary"]
        row = await conn.fetchrow("SELECT source,ok,posted_at,msg_id FROM farm_post_log WHERE resource_id=$1", bot)
        assert row["source"] == "heartbeat" and row["ok"] and row["posted_at"] is not None
        assert row["msg_id"] is None
    finally:
        await conn.close()
