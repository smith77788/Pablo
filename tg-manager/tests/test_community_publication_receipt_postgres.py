"""Native receipt transaction with synthetic Telegram only."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "accepted", "lost_ack", "wrong_chat", "missing_topic", "journal_failure", "foreign_queue",
    "cancel_before_send", "cancel_with_missing_section", "cancel_after_send",
])
async def test_community_material_receipt_is_confirmed_once(monkeypatch, migrated_local_dsn, case):
    from services import community_builder as cb

    monkeypatch.setattr(cb, "_publish_thread", AsyncMock(return_value=(True, 9)))
    hooks = cb.Hooks(*(AsyncMock() for _ in range(4)))
    network = AsyncMock()
    tg = SimpleNamespace(publish_once=network)
    if case == "lost_ack":
        network.side_effect = TimeoutError
    else:
        network.return_value = {"message_id": 521, "chat": {"id": -100991234}, "message_thread_id": 9}
    if case == "wrong_chat":
        network.return_value["chat"]["id"] = -100991235
    elif case == "missing_topic":
        network.return_value.pop("message_thread_id")
    owner = 9731203
    async with asyncpg.create_pool(migrated_local_dsn, max_size=3, min_size=1) as pool:
        community_id = await pool.fetchval(
            "INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,-100991234) RETURNING id",
            owner,
        )
        material_id = await pool.fetchval(
            "INSERT INTO cb_kb_articles(community_id,title,body) VALUES($1,'Fixture','body') RETURNING id",
            community_id,
        )
        params = {"community_id": community_id, "target": "kb", "id": material_id}
        op_id = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params)
               VALUES($1,'community_publish','running',$2::jsonb) RETURNING id""",
            owner + 1 if case == "foreign_queue" else owner, json.dumps(params),
        )
        async def cancel():
            await pool.execute("UPDATE operation_queue SET status='cancelled' WHERE id=$1", op_id)

        if case in ("cancel_before_send", "cancel_with_missing_section"):
            async def cancel_while_resolving_topic(*args):
                await cancel()
                return (False, None) if case == "cancel_with_missing_section" else (True, 9)

            cb._publish_thread.side_effect = cancel_while_resolving_topic
        elif case == "cancel_after_send":
            async def cancel_after_admission(*args, **kwargs):
                await cancel()
                return network.return_value

            network.side_effect = cancel_after_admission
        if case == "journal_failure":
            await pool.execute("""
                CREATE FUNCTION fixture_refuse_publication_journal() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'synthetic journal failure'; END;
                $$;
                CREATE TRIGGER fixture_refuse_publication_journal BEFORE INSERT ON operation_log
                FOR EACH ROW EXECUTE FUNCTION fixture_refuse_publication_journal();
            """)
        result = await cb.run_publish(pool, tg, owner_id=owner, params=params, hooks=hooks, op_id=op_id)
        journal = await pool.fetch("SELECT target,status,message,acc_id FROM operation_log WHERE op_id=$1", op_id)
        mid = await pool.fetchval("SELECT tg_message_id FROM cb_kb_articles WHERE id=$1", material_id)
        if case in ("accepted", "cancel_after_send"):
            assert result["status"] == "done" and result["ok"] == 1
            assert mid == 521
            assert len(journal) == 1
            assert tuple(journal[0]) == (f"kb:{material_id}", "ok",
                "Telegram подтвердил публикацию · бот сообщества · чат -100991234 · тема 9 · сообщение 521 · «Fixture»",
                None)
            hooks.progress.assert_awaited_once_with(1)
        else:
            assert result["status"] == "partial" and result["ok"] == 0
            assert mid == (None if case == "foreign_queue" else -1) and not journal
            hooks.progress.assert_not_awaited()
        repeated = await cb.run_publish(pool, tg, owner_id=owner, params=params, hooks=hooks, op_id=op_id)
        assert repeated["ok"] == 0
        assert repeated["status"] == ("done" if case == "accepted" else "partial")
        if case in ("foreign_queue", "cancel_before_send", "cancel_with_missing_section"):
            assert "Новая отправка не выполнена" in result["summary"]
            network.assert_not_awaited()
        else:
            network.assert_awaited_once()


def test_publication_params_only_show_owned_card_safe_fields():
    from services.op_params_view import describe

    assert describe("community_publish", {
        "target": "kb", "community_id": 12, "id": "52", "title": "raw title",
        "text": "raw content", "api_token": "private text",
    }) == [
        {"label": "Материал", "value": "статья базы знаний"},
        {"label": "Сообщество", "value": "12"},
        {"label": "ID материала", "value": "52"},
    ]


@pytest.mark.asyncio
async def test_old_queue_done_does_not_claim_publication_in_owner_views(monkeypatch, migrated_local_dsn):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    owner, key = 97390413, "disposable-community-publication-receipt"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)

    def headers(uid):
        return {"Authorization": "Bearer " + make_token(uid, key)}

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        async def create_op(material_id):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items,params,result)
                   VALUES($1,'community_publish','done',1,1,$2::jsonb,'{"message_id":521}'::jsonb)
                   RETURNING id""", owner, json.dumps({"target":"kb","community_id":5,"id":material_id}),
            )

        unknown = await create_op(17)
        recorded = await create_op(18)
        await pool.execute(
            """INSERT INTO operation_log(op_id,step_num,target,status,message)
               VALUES($1,1,'kb:18','ok','Telegram подтвердил публикацию')""", recorded,
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def get(path, uid=owner, status=200):
                async with client.get("/api/miniapp/" + path, headers=headers(uid) if uid else {}) as resp:
                    data = await resp.json()
                    assert resp.status == status, data
                    return data

            listed = await get("operations?op_type=community_publish")
            seen = {o["id"]: o for o in listed["operations"]}
            assert seen[unknown]["publication_unconfirmed"] is True
            assert seen[recorded]["publication_unconfirmed"] is False
            detail = await get(f"operation/{unknown}")
            assert detail["publication_unconfirmed"] is True
            assert "не подтверждена" in detail["screen"]["outcome"]["lines"][0]
            assert "бота" in detail["screen"]["admission"]["text"]
            assert {"label": "ID материала", "value": "17"} in detail["params_view"]
            assert not (await get(f"operation/{recorded}")).get("publication_unconfirmed")
            await get(f"operation/{unknown}", uid=owner+1, status=404)
            await get(f"operation/{unknown}", uid=0, status=401)
