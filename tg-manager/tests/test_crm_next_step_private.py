"""Synthetic signed CRM next-step tests; no live model or customer action."""
import json
import logging
from datetime import datetime, timezone

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import ai_gateway, crm_next_step as ns, mini_app_api, mini_app_uch
from services.contacts_hub import crm_engine
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER, OTHER, PEER = 993894, 993895, 7700993894
PRIVATE, FOREIGN = "SYNTHETIC_PRIVATE_NEXT_STEP", "SYNTHETIC_OTHER_NEXT_STEP"
SECRET = "1:synthetic-next-step-test"


@pytest.mark.asyncio
@pytest.mark.parametrize("external", [False, True])
@pytest.mark.parametrize("mode", ["false", "truthy", "probe_error", "secondary_error", "local", "blocked_race", "provider_error", "reply_error", "remote_reply", "revoked_reply"])
async def test_signed_next_step_privacy(monkeypatch, migrated_local_dsn, mode, external, caplog):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setenv("BOT_TOKEN", SECRET)
    monkeypatch.setattr(ns, "_cache", {})
    # CRM-wide permission does not authorize raw private contact fields.
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", external)
    caplog.set_level(logging.DEBUG)
    prompts, calls = [], []
    original = ns.build_prompt

    def build(ctx, now):
        prompts.append(True)
        return original(ctx, now)

    def available():
        if mode == "probe_error":
            raise RuntimeError(PRIVATE)
        return {"false": False, "truthy": "yes", "secondary_error": False}.get(mode, True)

    async def chat(messages, **kw):
        calls.append((messages, kw))
        if mode == "provider_error":
            raise RuntimeError(PRIVATE)
        if mode == "blocked_race":
            return ai_gateway.AiReply(privacy_blocked=True, errors=[PRIVATE], text='{"action":"must not be used"}')
        if mode == "reply_error":
            return ai_gateway.AiReply(errors=[PRIVATE], providers=["local"])
        if mode == "remote_reply":
            return ai_gateway.AiReply(text='{"action":"must not be used"}', provider="openrouter")
        if mode == "revoked_reply":
            monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
        return ai_gateway.AiReply(text='{"action":"Синтетическая локальная подсказка","message":"","brief":[]}',
                                  provider="local", providers=["local"])

    if mode == "secondary_error":
        async def fail_history(*a, **kw):
            raise RuntimeError(PRIVATE)
        monkeypatch.setattr(crm_engine, "get_stage_history", fail_history)
    monkeypatch.setattr(ns, "build_prompt", build)
    monkeypatch.setattr(ai_gateway, "local_model_available", available)
    monkeypatch.setattr(ai_gateway, "chat", chat)
    now = datetime.now(timezone.utc)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        contacts = {}
        for owner, marker in [(OWNER, PRIVATE), (OTHER, FOREIGN)]:
            cid = await pool.fetchval(
                "INSERT INTO unified_contacts(owner_id,telegram_user_id,first_name,notes) "
                "VALUES($1,$2,$3,$4) RETURNING id", owner, PEER, marker + "_NAME", marker + "_NOTE")
            contacts[owner] = str(cid)
            await pool.execute(
                "INSERT INTO contact_crm(owner_id,contact_id,stage) VALUES($1,$2,'proposal')", owner, cid)
            await pool.execute(
                "INSERT INTO bot_sales_dialogs(owner_id,bot_id,customer_chat_id,history,last_at) "
                "VALUES($1,$2,$3,$4::jsonb,$5)", owner, owner+1000, PEER,
                json.dumps([{"role":"user","content":"Цена 52 " + marker, "at":now.isoformat()}]), now)
        before = await pool.fetch("SELECT owner_id,history FROM bot_sales_dialogs ORDER BY owner_id")
        before_crm = await pool.fetch("SELECT owner_id,stage FROM contact_crm ORDER BY owner_id")
        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def step(contact, actor, fresh=True):
                headers = {"Authorization":"Bearer " + make_token(actor, SECRET)} if actor else {}
                async with client.post(f"/api/miniapp/uch/contacts/{contact}/crm/next-step",
                                       headers=headers, json={"fresh":fresh}) as resp:
                    return resp.status, await resp.json()
            assert (await step(contacts[OWNER], 0))[0] == 401
            assert (await step(contacts[OTHER], OWNER))[0] == 404
            assert not prompts and not calls
            status, out = await step(contacts[OWNER], OWNER)
            assert status == 200 and out["read"]["bot"] == 1
            assert FOREIGN not in str(out)
            if mode in ("false","truthy","probe_error","secondary_error"):
                assert not prompts and not calls
            else:
                assert len(prompts) == len(calls) == 1
                messages, kw = calls[0]
                assert kw["local_only"] is True and kw["owner_id"] == OWNER
                assert PRIVATE+"_NAME" in str(messages) and PRIVATE+"_NOTE" in str(messages)
                assert "Цена 52 "+PRIVATE in str(messages) and FOREIGN not in str(messages)
            if mode == "local":
                assert out["by"] == "model" and out["action"] == "Синтетическая локальная подсказка"
                monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
                status, fallback = await step(contacts[OWNER], OWNER, fresh=False)
                assert status == 200 and fallback["by"] == "rules" and fallback["privacy_blocked"] is True
                assert len(prompts) == len(calls) == 1, "retired readiness reused cached AI output"
            else:
                assert out["by"] == "rules" and out["action"] == "Ответить на последнее сообщение"
                assert "по правилам" in out["note"]
                if mode in ("false","truthy","probe_error","secondary_error","blocked_race","revoked_reply"):
                    assert out["privacy_blocked"] is True and "Локальная модель" in out["note"]
                if mode == "remote_reply":
                    assert out["privacy_blocked"] is True and "Локальность ответа" in out["note"]
            assert PRIVATE not in caplog.text and FOREIGN not in caplog.text
            assert await pool.fetch("SELECT owner_id,history FROM bot_sales_dialogs ORDER BY owner_id") == before
            assert await pool.fetch("SELECT owner_id,stage FROM contact_crm ORDER BY owner_id") == before_crm


@pytest.mark.asyncio
async def test_signed_next_step_primary_failure_redacts_log(monkeypatch, migrated_local_dsn, caplog):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setenv("BOT_TOKEN", SECRET)

    async def fail(*a, **kw):
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(ns, "gather", fail)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async with client.post("/api/miniapp/uch/contacts/00000000-0000-0000-0000-000000000001/crm/next-step",
                                   headers={"Authorization":"Bearer "+make_token(OWNER, SECRET)}, json={}) as resp:
                assert resp.status == 500
                assert PRIVATE not in await resp.text()
    assert PRIVATE not in caplog.text
