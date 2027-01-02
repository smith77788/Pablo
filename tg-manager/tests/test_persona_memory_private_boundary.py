"""Private persona memory rebuilds: local-only, owner-scoped, pending state retained."""
from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import ai_gateway, bg_tasks, mini_app_api as api, persona_voice as pv
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn


@pytest.fixture(autouse=True)
def _owner_keeps_dialogs_local(monkeypatch):
    """Эти проверки — про режим, где владелец держит диалоги локально
    (ai_gateway.DIALOG_AI_EXTERNAL = False). С 01.01.2027 по решению владельца
    он выключен, но режим остаётся и должен работать как раньше."""
    from services import ai_gateway as _gw
    monkeypatch.setattr(_gw, "DIALOG_AI_EXTERNAL", False)


OWNER, OTHER = 953006001, 953006002
SECRET = "synthetic-persona-memory-key-0600"
PRIVATE = "SYNTHETIC_PRIVATE_PERSONA_MEMORY_0600"
FOREIGN = "SYNTHETIC_FOREIGN_PERSONA_MEMORY_0600"


def _ready(mode):
    if mode == "exception":
        raise RuntimeError(PRIVATE)
    return mode


@pytest.mark.parametrize("mode", [False, "truthy", "exception"])
async def test_no_private_input_read_before_local_readiness(monkeypatch, caplog, mode):
    calls = []

    class Pool:
        async def fetchrow(self, *a):
            calls.append("read")
            return None

    async def gateway(*a, **kw):
        calls.append("provider")
        return ai_gateway.AiReply()

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: _ready(mode))
    monkeypatch.setattr(ai_gateway, "chat", gateway)
    pool = Pool()
    assert await pv.consolidate(pool, 7, owner_id=OWNER) is None
    assert await pv.consolidate_peer(pool, 7, 9, owner_id=OWNER) == ""
    assert calls == [] and PRIVATE not in caplog.text


@pytest.mark.parametrize("owner", [None, 0, -1])
async def test_missing_owner_denies_before_private_read_even_if_model_ready(monkeypatch, owner):
    calls = []

    class Pool:
        async def fetchrow(self, *a):
            calls.append("read")
            return None

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    assert await pv.consolidate(Pool(), 7, owner_id=owner) is None
    assert await pv.consolidate_peer(Pool(), 7, 9, owner_id=owner) == ""
    assert calls == []


async def _seed(pool):
    pid = await pool.fetchval(
        "INSERT INTO persona_profiles(owner_id,persona_name,self_facts,memory_enabled) "
        "VALUES($1,'Synthetic Persona','old facts',TRUE) RETURNING id", OWNER)
    await pool.execute("INSERT INTO persona_memory(persona_id,owner_id,event_type,content) "
                       "VALUES($1,$2,'message',$3),($1,$4,'message',$5)", pid, OWNER,
                       "Я живу в Казани. " + PRIVATE, OTHER, FOREIGN)
    await pool.execute("INSERT INTO persona_peers(persona_id,owner_id,peer_tg_id,peer_name,lines,notes,exchanges) "
                       "VALUES($1,$2,9,'Synthetic Peer',$3,'old notes',4),($1,$4,10,'Foreign Peer',$5,'foreign notes',4)",
                       pid, OWNER, ["Он: Я живу в Казани. " + PRIVATE], OTHER, [FOREIGN])
    return pid


async def _snapshot(pool, pid):
    return (
        await pool.fetchrow("SELECT self_facts,self_facts_at,memory_enabled FROM persona_profiles WHERE id=$1", pid),
        await pool.fetch("SELECT * FROM persona_memory WHERE persona_id=$1 ORDER BY id", pid),
        await pool.fetch("SELECT * FROM persona_peers WHERE persona_id=$1 ORDER BY id", pid),
    )


async def test_signed_manual_and_background_keep_pending_without_confirmed_local_result(
        monkeypatch, caplog, migrated_local_dsn):
    import asyncpg

    calls = []
    state = {"ready": False, "reply": "blocked"}

    async def gateway(messages, **kw):
        calls.append((messages, kw))
        if state["reply"] == "blocked":
            return ai_gateway.AiReply(text="unconfirmed", privacy_blocked=True)
        if state["reply"] == "error":
            raise RuntimeError(PRIVATE)
        if state["reply"] == "empty":
            return ai_gateway.AiReply()
        return ai_gateway.AiReply(text="confirmed local fixture")

    monkeypatch.setattr(api, "_bot_token", lambda: SECRET)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: state["ready"])
    monkeypatch.setattr(ai_gateway, "chat", gateway)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        pid = await _seed(pool)
        before = await _snapshot(pool, pid)
        app = web.Application()
        api.setup_routes(app, pool)
        headers = lambda uid: {"Authorization": "Bearer " + make_token(uid, SECRET)}
        url = f"/api/miniapp/persona/{pid}/memory/rebuild"
        async with TestClient(TestServer(app)) as client:
            assert (await client.post(url, headers=headers(OTHER), json={})).status == 404
            assert (await client.post(url, json={})).status == 401
            r = await client.post(url, headers=headers(OWNER), json={})
            assert r.status == 422 and (await r.json())["privacy_blocked"] is True
            assert await pv.consolidate(pool, pid, owner_id=OWNER) is None
            assert await pv.consolidate_peer(pool, pid, 9, owner_id=OWNER) == ""
            assert calls == [] and await _snapshot(pool, pid) == before
            await pool.execute("UPDATE persona_profiles SET memory_enabled=FALSE WHERE id=$1", pid)
            assert (await client.post(url, headers=headers(OWNER), json={})).status == 409
            assert calls == []
            await pool.execute("UPDATE persona_profiles SET memory_enabled=TRUE WHERE id=$1", pid)
            state["ready"] = True
            for mode in ("blocked", "error", "empty"):
                state["reply"] = mode
                calls.clear()
                r = await client.post(url, headers=headers(OWNER), json={})
                assert r.status == 422
                if mode == "blocked":
                    assert (await r.json())["privacy_blocked"] is True
                assert await pv.consolidate_peer(pool, pid, 9, owner_id=OWNER) == ""
                assert len(calls) == 2 and all(kw["local_only"] is True for _, kw in calls)
                assert all(kw["owner_id"] == OWNER for _, kw in calls)
                assert FOREIGN not in str(calls) and PRIVATE in str(calls)
                assert await _snapshot(pool, pid) == before

            calls.clear()
            assert await pv.consolidate(pool, pid, owner_id=OTHER) is None
            assert await pv.consolidate_peer(pool, pid, 9, owner_id=OTHER) == ""
            assert await pv.consolidate_peer(pool, pid, 10, owner_id=OWNER) == ""
            assert calls == [] and await _snapshot(pool, pid) == before
            state["reply"] = "success"
            # A real write failure after the marker update must not lose the old receipt.
            await pool.execute(f"""
                CREATE FUNCTION private_memory_fault() RETURNS trigger AS $$
                BEGIN RAISE EXCEPTION '{PRIVATE}'; END;
                $$ LANGUAGE plpgsql;
                CREATE TRIGGER private_memory_fault BEFORE DELETE ON persona_memory
                FOR EACH ROW EXECUTE FUNCTION private_memory_fault();
            """)
            try:
                with monkeypatch.context() as scoped:
                    scoped.setattr(pv, "MEMORY_KEEP", 0)
                    failed = await client.post(url, headers=headers(OWNER), json={})
                    assert failed.status == 422 and PRIVATE not in str(await failed.json())
                assert await _snapshot(pool, pid) == before
            finally:
                await pool.execute("DROP TRIGGER private_memory_fault ON persona_memory;"
                                   "DROP FUNCTION private_memory_fault()")
            r = await client.post(url, headers=headers(OWNER), json={})
            assert r.status == 200 and (await r.json())["self_facts"] == "confirmed local fixture"
            assert await pv.consolidate_peer(pool, pid, 9, owner_id=OWNER) == "confirmed local fixture"
            assert all(kw["local_only"] is True for _, kw in calls)
            assert FOREIGN not in str(calls)
        after = await _snapshot(pool, pid)
        assert after[0]["self_facts"] == "confirmed local fixture"
        assert after[0]["self_facts_at"] is not None
        assert after[2][0]["notes"] == "confirmed local fixture" and after[2][0]["notes_exchanges"] == 4
        assert after[2][1] == before[2][1]
        assert after[1] == before[1]
        assert PRIVATE not in caplog.text


async def test_background_remember_and_note_peer_keep_pending_on_privacy_stop(monkeypatch, migrated_local_dsn):
    import asyncpg

    running, calls = [], []

    async def gateway(*a, **kw):
        calls.append(kw)
        return ai_gateway.AiReply()

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    monkeypatch.setattr(ai_gateway, "chat", gateway)
    monkeypatch.setattr(pv, "CONSOLIDATE_EVERY", 1)
    monkeypatch.setattr(pv, "PEER_CONSOLIDATE_EVERY", 1)
    monkeypatch.setattr(bg_tasks, "spawn", lambda coro, **kw: running.append(coro))
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        pid = await _seed(pool)
        p = await pv._pe.get_persona_by_id(pool, pid)
        voice = pv.Voice(account_id=1, persona=p)
        assert await pv.remember(pool, voice, "chat", PRIVATE, owner_id=OWNER)
        assert await pv.note_peer(pool, voice, 9, "Synthetic Peer", PRIVATE, "Synthetic reply", owner_id=OWNER)
        assert len(running) == 2
        before = await _snapshot(pool, pid)
        for task in running:
            await task
        assert calls == [] and await _snapshot(pool, pid) == before
        assert before[0]["self_facts_at"] is None and before[2][0]["notes_exchanges"] == 0
