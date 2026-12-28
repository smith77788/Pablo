"""Synthetic private owner preview and mixed candidate judge never route externally."""
from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import ai_gateway, mini_app_api as api, persona_engine as pe, persona_voice as pv
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn

OWNER, OTHER = 95003101, 95003102
SECRET = "synthetic-persona-preview-auth"
PRIVATE = "SYNTHETIC_PRIVATE_PREVIEW_0500"
SAVED = "SYNTHETIC_SAVED_OWNER_MEMORY_0500"
PATH = "/api/miniapp/persona/preview"
FORM = {"persona_name": "Тест", "bio": PRIVATE, "message": PRIVATE,
        "sample_messages": [PRIVATE], "memory_enabled": True, "quality": "best",
        "ai_provider": "anthropic", "ai_model": "remote-model"}


@pytest.fixture(autouse=True)
def _private_contour(monkeypatch):
    """Эти тесты — про закрытый контур: владелец не пускал переписку во внешние модели.
    Открытый путь (решение King 28.12 «Открыть и их») проверяет
    tests/test_persona_and_price_read_with_the_model.py."""
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", False)


def _ready(mode):
    if mode == "error":
        raise RuntimeError(PRIVATE)
    return mode


def _auth(uid=OWNER, secret=SECRET):
    return {"Authorization": "Bearer " + make_token(uid, secret)}


@pytest.mark.parametrize("mode", [False, "error", "truthy"])
async def test_preview_denies_before_prompt_memory_or_provider_selection(monkeypatch, caplog, mode):
    from services import ai_claude
    from services.contacts_hub import legacy_crm
    calls = []

    class Pool:
        async def fetchrow(self, *a):
            calls.append("memory")
            return None

    def prompt(*a, **kw):
        calls.append("prompt")
        return PRIVATE

    async def gateway(*a, **kw):
        calls.append("gateway")
        return ai_gateway.AiReply()

    monkeypatch.setattr(api, "_bot_token", lambda: SECRET)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: _ready(mode))
    async def no_startup(*a, **kw):
        return None

    # Only unrelated startup migrations/backfill are stubbed for this no-DB negative.
    monkeypatch.setattr(api, "apply_inline_migrations", no_startup)
    monkeypatch.setattr(legacy_crm, "run_backfill_once", no_startup)
    app = web.Application()
    api.setup_routes(app, Pool())
    monkeypatch.setattr(pe, "build_persona_system_prompt", prompt)
    monkeypatch.setattr(ai_gateway, "chat", gateway)

    def configured():
        calls.append("provider-selection")
        return True

    monkeypatch.setattr(ai_claude, "enabled", configured)
    async with TestClient(TestServer(app)) as client:
        r = await client.post(PATH, headers=_auth(), json={**FORM, "persona_id": 90})
        assert r.status == 422
        body = await r.json()
        assert body["privacy_blocked"] is True
        assert "Локальная модель" in body["error"] and PRIVATE not in str(body)
        assert calls == []
        assert (await client.post(PATH, headers=_auth(secret="synthetic-different-preview-secret"), json=FORM)).status == 401
        assert calls == []
    assert PRIVATE not in caplog.text


@pytest.mark.parametrize("mode", [False, "error", "truthy"])
async def test_judge_unavailable_is_rules_without_prompt_or_gateway(monkeypatch, caplog, mode):
    class Voice:
        @property
        def prompt(self):
            raise AssertionError("must not read private prompt")

    calls = []

    async def gateway(*a, **kw):
        calls.append(kw)
        return ai_gateway.AiReply()

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: _ready(mode))
    monkeypatch.setattr(ai_gateway, "chat", gateway)
    text, info = await pv.pick_best(["А", "Б"], Voice(), context=PRIVATE, owner_id=OWNER, use_judge=True)
    assert text == "А" and info["by"] == "rules" and calls == []
    assert PRIVATE not in caplog.text


@pytest.mark.parametrize("blocked", [True, False], ids=["blocked_with_text", "local_exception"])
async def test_judge_local_gateway_failure_never_leaks_or_accepts_blocked(monkeypatch, caplog, blocked):
    calls = []

    async def gateway(messages, **kw):
        calls.append(kw)
        if blocked:
            return ai_gateway.AiReply(text='{"best": 2, "why": "not confirmed"}', privacy_blocked=True)
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", gateway)
    text, info = await pv.pick_best(["А", "Б"], None, context=PRIVATE, owner_id=OWNER, use_judge=True)
    assert text == "А" and info["by"] == "rules"
    assert len(calls) == 1 and calls[0]["local_only"] is True
    assert PRIVATE not in caplog.text


async def test_signed_preview_local_only_and_owner_memory(monkeypatch, caplog, migrated_local_dsn):
    import asyncpg
    from services import ai_claude

    calls = []
    mode = "local"

    async def gateway(messages, **kw):
        calls.append((messages, kw))
        if mode == "blocked":
            return ai_gateway.AiReply(text="Не подтверждено", privacy_blocked=True)
        if mode == "error":
            raise RuntimeError(PRIVATE)
        if kw["task"] == ai_gateway.TASK_BACKGROUND:
            return ai_gateway.AiReply(text='{"best": 1, "why": "локальная оценка"}')
        return ai_gateway.AiReply(text=f"Ответ номер {len(calls)}", model="synthetic-local")

    monkeypatch.setattr(api, "_bot_token", lambda: SECRET)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", gateway)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        aid = await pool.fetchval("INSERT INTO tg_accounts(owner_id,phone,session_str,is_active) "
                                  "VALUES($1,'synthetic-preview-owner','synthetic',true) RETURNING id", OWNER)
        app = web.Application()
        api.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            r = await client.post("/api/miniapp/persona", headers=_auth(), json={**FORM, "account_id": aid})
            assert r.status == 200
            pid = (await r.json())["persona"]["id"]
            await pool.execute("UPDATE persona_profiles SET self_facts=$2 WHERE id=$1", pid, SAVED)
            before = await pool.fetchrow("SELECT * FROM persona_profiles WHERE id=$1", pid)
            selections = []

            def no_select():
                selections.append("external provider selection")
                return True
            monkeypatch.setattr(ai_claude, "enabled", no_select)
            for uid in (OWNER, OTHER):
                calls.clear()
                r = await client.post(PATH, headers=_auth(uid), json={**FORM, "persona_id": pid})
                assert r.status == 200
                body = await r.json()
                assert body["reply"] and body["picked_by"] == "judge"
                assert len(calls) == 4 and all(kw["local_only"] is True for _, kw in calls)
                assert all(kw["owner_id"] == uid for _, kw in calls)
                assert all(not kw.get("prefer_provider") and not kw.get("prefer_model") for _, kw in calls)
                assert (SAVED in str(calls)) == (uid == OWNER)
            for mode in ("blocked", "error"):
                calls.clear()
                r = await client.post(PATH, headers=_auth(), json={**FORM, "persona_id": pid})
                assert r.status == 422
                body = await r.json()
                assert "reply" not in body and PRIVATE not in str(body)
                if mode == "blocked":
                    assert body["privacy_blocked"] is True
                assert len(calls) == 3 and all(kw["local_only"] is True for _, kw in calls)
            assert selections == []
            assert await pool.fetchrow("SELECT * FROM persona_profiles WHERE id=$1", pid) == before
            assert PRIVATE not in caplog.text
