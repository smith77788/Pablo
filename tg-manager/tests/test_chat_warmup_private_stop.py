"""Protective-only checks: no private model inputs or substitute actions."""
from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import ai_claude, ai_gateway, ai_providers, chat_warmup as cw, spintax_ai
from services import account_manager, operation_bus, persona_voice, mini_app_api, mini_app_warmup
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn
from tests.test_chat_warmup_turn_runs_through_the_queue import _Pool, SESSION

PRIVATE = "SYNTHETIC_PRIVATE_CHAT_0530"


@pytest.mark.parametrize("provider", ["", "anthropic"])
async def test_mixed_generation_never_prepares_or_routes_private_text(monkeypatch, provider):
    calls = []

    def discovered(*a, **k):
        calls.append("discovery")
        return True

    def prompt(*a, **k):
        calls.append("prompt")
        return PRIVATE, PRIVATE

    async def external(*a, **k):
        calls.append("provider")
        return ai_gateway.AiReply(text="unconfirmed")

    async def fallback(*a, **k):
        calls.append("fallback")
        return "unconfirmed"

    monkeypatch.setattr(ai_claude, "enabled", discovered)
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [object()])
    monkeypatch.setattr(cw, "build_dialogue_prompt", prompt)
    monkeypatch.setattr(ai_gateway, "chat", external)
    monkeypatch.setattr(ai_claude, "complete", fallback)
    monkeypatch.setattr(spintax_ai, "complete", fallback)
    monkeypatch.setattr(cw, "_groq_complete_detailed", fallback)
    text, reason = await cw.generate_reply_detailed(
        PRIVATE, [{"text": PRIVATE}], {"text": PRIVATE}, PRIVATE, "mixed",
        engine={"provider": provider, "owner_id": 42})
    assert text is None and "внешняя передача запрещена" in reason
    assert PRIVATE not in reason
    assert calls == []
    assert await cw.generate_reply(PRIVATE, [], None, PRIVATE, "mixed") is None
    assert calls == []


@pytest.mark.parametrize("mode", ["seed", "engage", "mixed"])
async def test_due_turn_and_queue_stop_before_any_account_or_transport(monkeypatch, mode):
    calls = []

    async def forbidden(*a, **k):
        calls.append("external-or-account")
        raise AssertionError("must not access account or transport")

    monkeypatch.setattr(cw, "fleet_availability", forbidden)
    monkeypatch.setattr(account_manager, "_connect_and_track", forbidden)
    monkeypatch.setattr(cw, "_resolve_and_join", forbidden)
    monkeypatch.setattr(persona_voice, "load", forbidden)
    monkeypatch.setattr(cw, "generate_reply_detailed", forbidden)
    monkeypatch.setattr(operation_bus, "submit", forbidden)
    pool = _Pool()
    sess = {**SESSION, "mode": mode, "react_pct": 60, "topics": PRIVATE}
    turn = await cw.play_turn(pool, sess)
    assert turn["status"] == "skip" and "внешняя передача запрещена" in turn["reason"]
    assert turn["account_id"] is None and PRIVATE not in turn["reason"]
    assert await cw.enqueue_turn(pool, sess) is None
    assert calls == []
    assert all("messages_sent" not in sql and "last_seen_msg" not in sql for sql, _ in pool.executed)
    logs = [args for sql, args in pool.executed if "INSERT INTO chat_warmup_log" in sql]
    assert len(logs) == 2 and all(args[4] == "skipped" and args[6:] == (None, None) for args in logs)


async def test_existing_queued_executor_records_skip_not_success(monkeypatch):
    from services import chat_warmup_turn as executor
    calls = []

    async def forbidden(*a, **kw):
        calls.append("external-or-account")
        raise AssertionError("must not access account or transport")

    monkeypatch.setattr(cw, "fleet_availability", forbidden)
    monkeypatch.setattr(account_manager, "_connect_and_track", forbidden)
    monkeypatch.setattr(cw, "_resolve_and_join", forbidden)
    monkeypatch.setattr(operation_bus, "submit", forbidden)
    pool = _Pool(session={**SESSION, "mode": "mixed", "topics": PRIVATE})
    result = await executor.exec_chat_warmup(pool, None, 99, SESSION["owner_id"],
                                           {"session_id": SESSION["id"], "scheduled": True})
    assert (result["ok"], result["failed"], result["skipped"]) == (0, 0, 1)
    assert "внешняя передача запрещена" in result["summary"]
    row, = pool.journal()
    assert row[2] == "skip" and "внешняя передача запрещена" in row[3] and row[4] is None
    assert calls == [] and PRIVATE not in str(result)


async def test_signed_owner_sees_current_privacy_stop_with_old_success(monkeypatch, migrated_local_dsn):
    import asyncpg

    owner, stranger = 953005301, 953005302
    secret = "synthetic-private-chat-key-0530"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    admins = set()
    roles = []

    def is_admin(uid):
        roles.append(uid)
        return uid in admins

    monkeypatch.setattr(mini_app_api, "_is_admin", is_admin)
    calls = []

    def configured(*a, **k):
        calls.append("discovery")
        return True

    async def forbidden(*a, **k):
        calls.append("transport")
        raise AssertionError("actual account/transport must not be used")

    monkeypatch.setattr(ai_claude, "enabled", configured)
    monkeypatch.setattr(ai_providers, "configured_providers", configured)
    monkeypatch.setattr(cw, "_resolve_and_join", forbidden)
    monkeypatch.setattr(account_manager, "_connect_and_track", forbidden)
    monkeypatch.setattr(operation_bus, "submit", forbidden)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        s = await cw.create_session(pool, owner, "@synthetic", [12, 13], topics=PRIVATE)
        await cw._log(pool, s, "ok", text="historical synthetic receipt", account_id=12)
        before = await pool.fetchrow("SELECT messages_sent,last_seen_msg,status FROM chat_warmup_sessions WHERE id=$1", s["id"])
        app = web.Application()
        mini_app_warmup.setup_routes(app, pool)
        headers = lambda uid: {"Authorization": "Bearer " + make_token(uid, secret)}
        url = f"/api/miniapp/chatwarmup/session/{s['id']}"
        async with TestClient(TestServer(app)) as client:
            response = await client.get(url, headers=headers(owner))
            assert response.status == 200
            data = await response.json()
            assert "внешняя передача запрещена" in data["hint"]
            assert "администратор платформы" in data["hint"]
            assert "/admin" not in data["hint"] and "AI-ключи" not in data["hint"]
            assert any("внешняя передача запрещена" in r for r in data["diagnose"]["global"])
            admins.add(owner)
            admin_response = await client.get(url, headers=headers(owner))
            assert admin_response.status == 200
            admin_data = await admin_response.json()
            assert "Проверьте" in admin_data["hint"]
            assert "внешняя передача запрещена" in admin_data["hint"]
            assert "/admin" not in admin_data["hint"] and "AI-ключи" not in admin_data["hint"]
            assert admin_data["hint"] != data["hint"]
            assert (await client.get(url, headers=headers(stranger))).status == 404
            assert (await client.get(url)).status == 401
            assert roles == [owner, owner]
        assert (await cw.play_turn(pool, s))["status"] == "skip"
        assert await cw.enqueue_turn(pool, s) is None
        after = await pool.fetchrow("SELECT messages_sent,last_seen_msg,status FROM chat_warmup_sessions WHERE id=$1", s["id"])
        assert before == after
        assert await pool.fetchval("SELECT count(*) FROM chat_warmup_log WHERE session_id=$1 AND status='ok'", s["id"]) == 1
        assert calls == []
