"""Manual-only public suggestion: signed request, durable quota, no external data."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import ai_gateway, ai_providers, llm_gate, mini_app_auth
from services.resource_lifecycle import manual_ai
from services.resource_lifecycle.store import LifecycleError

SECRET = "synthetic-bot-signer-only-not-real"
MODEL = "unit/free:free"
ROUTE = ai_providers.OPENROUTER_DEFAULT_BASE_URL
PRIVATE = "SYNTHETIC_PRIVATE_CANARY"


async def authorized():
    return None


def data(n, theme="nature"):
    return {"theme": theme, "request_id": f"{n:032x}"}


def test_static_public_vocabulary_and_inputs():
    assert manual_ai.public_prompt("nature") and PRIVATE not in manual_ai.public_prompt("nature")
    assert manual_ai.public_prompt(PRIVATE) is None
    assert manual_ai.validated_suggestion("nature", "Тихий лес") == "Тихий лес"
    for bad in ("лес", "тихий лес!", "тихий\nлес", "тихий  лес", "#лес тихий", "@лес тихий",
                "https://example.com лес", "лес лечит рак", "тихий тихий лес", "тихий зелёный",
                "новый вопрос", "тихий лес ветер дождь рассвет горизонт", "тихий лес 2", None, {}):
        assert manual_ai.validated_suggestion("nature", bad) is None


@pytest.fixture
async def pg():
    import asyncpg
    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    if not dsn:
        pytest.skip("isolated PostgreSQL DSN required")
    schema = "farm_manual_test_" + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5, server_settings={"search_path": schema})
    try:
        migration = (Path(__file__).resolve().parents[1] / "schema_v692_farm_manual_ai.sql").read_text()
        await pool.execute(migration)
        await pool.execute(migration)  # additive idempotent rerun
        for name in ("schema_v380_owner_sessions.sql","schema_v381_owner_guard.sql"):
            await pool.execute((Path(__file__).resolve().parents[1] / name).read_text())
        for uid in (11,12,13,14,17):
            await pool.execute("INSERT INTO owner_sessions(owner_id,sid,device_fp) VALUES($1,$2,'synthetic')",uid,f"active-{uid}")
        yield pool
    finally:
        await pool.close()
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()


@pytest.mark.asyncio
async def test_signed_route_only_click_body_owner_and_claim(pg, monkeypatch):
    from services import mini_app_api, mini_app_resource_lifecycle, owner_sessions
    calls = []

    async def model(theme, *, authorize):
        calls.append(theme)
        assert theme == "nature"
        return "Тихий лес"

    monkeypatch.setattr(ai_gateway, "_complete_farm_manual_public", model)
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setattr(owner_sessions, "is_revoked", lambda sid: sid == "revoked")
    app = web.Application()
    mini_app_resource_lifecycle.setup_routes(app, pg)
    path = "/api/miniapp/lifecycle/drafts/suggest"
    async with TestClient(TestServer(app)) as client:
        def headers(uid, sid="active"):
            return {"Authorization": "Bearer " + mini_app_auth.make_token(uid, SECRET, sid=f"active-{uid}" if sid=="active" else sid)}
        a = await client.post(path, json=data(1))
        assert a.status == 401
        a = await client.post(path, json=data(1), headers=headers(11, "revoked"))
        assert a.status == 401
        a = await client.post(path, json=data(1), headers={"Authorization": "Bearer forged"})
        assert a.status == 401
        a = await client.post(path, json={**data(1), "owner_id": 12}, headers=headers(11))
        assert a.status == 400
        a = await client.post(path, json={**data(1), "body": PRIVATE}, headers=headers(11))
        assert a.status == 400
        a = await client.post(path, json=data(1, PRIVATE), headers=headers(11))
        assert a.status == 400
        a = await client.post(path, data=b'{"theme":"nature","theme":"general","request_id":"' + b'1'*32 + b'"}', headers=headers(11))
        assert a.status == 400
        a = await client.post(path, json={**data(1), "body": "x"*300}, headers=headers(11))
        assert a.status == 413
        async def oversized_chunks():
            yield b"x"*128
            yield b"x"*129
        a = await client.post(path, data=oversized_chunks(), headers=headers(11))
        assert a.status == 413
        assert calls == [] and await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims") == 0
        a = await client.post(path, json=data(1), headers=headers(11))
        assert a.status == 200 and await a.json() == {"ok": True, "suggestion": "Тихий лес"}
        assert a.headers["Cache-Control"] == "private, no-store"
        a = await client.post(path, json=data(1), headers=headers(11))
        assert a.status == 409
        a = await client.post(path, json=data(2), headers=headers(11))
        assert a.status == 429
        a = await client.post(path, json=data(1), headers=headers(12))
        assert a.status == 200  # same nonce, separate signed owner
        a = await client.post(path, json=data(3), headers=headers(13))
        assert a.status == 200
        a = await client.post(path, json=data(4), headers=headers(14))
        assert a.status == 429
        assert calls == ["nature"] * 3
        assert [r["owner_id"] for r in await pg.fetch("SELECT owner_id FROM farm_manual_ai_claims ORDER BY owner_id")] == [11,12,13]


@pytest.mark.asyncio
async def test_atomic_global_owner_and_nonce_real_pg(pg, monkeypatch):
    calls = []

    async def model(theme, *, authorize):
        calls.append(theme)
        await asyncio.sleep(0.01)
        return "Тихий лес"

    monkeypatch.setattr(ai_gateway, "_complete_farm_manual_public", model)
    await pg.execute("INSERT INTO farm_manual_ai_claims VALUES(999,$1,((CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::date)-31)", "f"*32)
    async def invoke(owner, nonce):
        try:
            return await manual_ai.suggest(pg, owner, data(nonce), authorize=authorized)
        except LifecycleError as e:
            return e.status
    results = await asyncio.gather(*(invoke(11, 1) for _ in range(8)),
                                   *(invoke(uid, uid) for uid in range(12, 20)))
    assert sum(isinstance(r, dict) for r in results) == 3
    assert len(calls) == 3 and all(r in (409,429) or isinstance(r,dict) for r in results)
    rows = await pg.fetch("SELECT owner_id,request_id FROM farm_manual_ai_claims")
    assert len(rows) == 3 and len({r["owner_id"] for r in rows}) == 3
    assert not any(r["owner_id"] == 999 for r in rows)


@pytest.mark.asyncio
async def test_claim_kept_on_model_failure_and_database_failure(pg, monkeypatch):
    calls = []

    async def fail(theme, *, authorize):
        calls.append(theme)
        raise TimeoutError(PRIVATE)

    monkeypatch.setattr(ai_gateway, "_complete_farm_manual_public", fail)
    with pytest.raises(LifecycleError) as err:
        await manual_ai.suggest(pg, 11, data(1), authorize=authorized)
    assert err.value.status == 503 and PRIVATE not in str(err.value)
    assert await pg.fetchval("SELECT COUNT(*) FROM farm_manual_ai_claims") == 1
    with pytest.raises(LifecycleError) as err:
        await manual_ai.suggest(pg, 11, data(1), authorize=authorized)
    assert err.value.status == 409 and calls == ["nature"]
    await pg.execute("DROP TABLE farm_manual_ai_claims")
    with pytest.raises(LifecycleError) as err:
        await manual_ai.suggest(pg, 12, data(2), authorize=authorized)
    assert err.value.status == 503 and calls == ["nature"]


def fake_provider(monkeypatch, *, response=None, failure=None, verified=None, endpoint=ROUTE):
    attempts, catalog, clients = [], [], []
    monkeypatch.setattr(ai_gateway, "_FARM_MANUAL_RATE_CACHE", None)
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [
        ai_providers.AiProvider("openrouter", "synthetic-key", endpoint, [MODEL, "paid/model"]),
    ])
    async def models(provider):
        catalog.append((provider.name, provider.base_url))
        return [MODEL, "second/free:free"] if verified is None else verified
    monkeypatch.setattr(ai_providers, "verified_va_free_text_models", models)
    async def none(*a, **kw): return None
    monkeypatch.setattr(llm_gate, "blocked_until", none)
    monkeypatch.setattr(llm_gate, "model_retired", none)
    monkeypatch.setattr(llm_gate, "note_ok", none)
    monkeypatch.setattr(llm_gate, "note_call", none)
    monkeypatch.setattr(llm_gate, "note_limit", none)
    class Response:
        async def __aenter__(self):
            if failure is not None:
                raise failure
            return self
        async def __aexit__(self,*a): return False
        async def iter_bytes(self,chunk_size):
            payload = response if response is not None else json.dumps({"choices":[{"finish_reason":"stop","message":{"content":"Тихий лес"}}]}).encode()
            yield payload
    def create(**kw):
        attempts.append(kw)
        return Response()
    class Http:
        def __init__(self, **kw):
            assert kw["follow_redirects"] is False and kw["trust_env"] is False
        async def __aenter__(self): return self
        async def __aexit__(self,*a): return False
    class Client:
        def __init__(self, **kw):
            assert isinstance(kw["http_client"], Http)
            clients.append(kw)
            self.chat = SimpleNamespace(completions=SimpleNamespace(with_streaming_response=SimpleNamespace(create=create)))
        async def __aenter__(self): return self
        async def __aexit__(self,*a): return False
    monkeypatch.setitem(sys.modules,"openai",SimpleNamespace(AsyncOpenAI=Client, DefaultAsyncHttpxClient=Http))
    return attempts, catalog, clients


@pytest.mark.asyncio
async def test_exact_one_model_and_verified_cache(monkeypatch):
    attempts, catalog, clients = fake_provider(monkeypatch)
    assert await ai_gateway._complete_farm_manual_public(PRIVATE,authorize=authorized) is None
    assert not attempts and not catalog
    assert await ai_gateway._complete_farm_manual_public("nature",authorize=authorized) == "Тихий лес"
    assert len(attempts) == len(catalog) == len(clients) == 1
    assert attempts[0]["messages"] == [{"role":"user","content":manual_ai.public_prompt("nature")}]
    assert attempts[0]["model"] == MODEL and attempts[0]["max_tokens"] == 32
    assert clients[0]["max_retries"] == 0 and clients[0]["base_url"] == ROUTE
    assert PRIVATE not in str(attempts)
    assert await ai_gateway._complete_farm_manual_public("nature",authorize=authorized) == "Тихий лес"
    assert len(catalog) == 1 and len(attempts) == 2  # second independent claim simulated
    monkeypatch.setattr(ai_gateway, "_FARM_MANUAL_RATE_CACHE",
                        (ai_gateway.time.monotonic()-ai_gateway._FARM_MANUAL_RATE_TTL-1,(MODEL,)))
    assert await ai_gateway._complete_farm_manual_public("nature",authorize=authorized) == "Тихий лес"
    assert len(catalog) == 2 and len(attempts) == 3
    monkeypatch.setattr(ai_gateway, "_FARM_MANUAL_RATE_CACHE", (ai_gateway.time.monotonic(),("paid/model",)))
    assert await ai_gateway._complete_farm_manual_public("nature",authorize=authorized) == "Тихий лес"
    assert len(catalog) == 3 and len(attempts) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("response,failure", [
    (b"x"*4097,None),(b'{}',None),
    (json.dumps({"choices":[{"finish_reason":"length","message":{"content":"Тихий лес"}}]}).encode(),None),
    (json.dumps({"choices":[{"finish_reason":"stop","message":{"content":"лес лечит рак"}}]}).encode(),None),
    (None,TimeoutError(PRIVATE)),(None,RuntimeError("429")),(None,RuntimeError("404")),
])
async def test_bad_provider_result_no_retry_no_fallback(monkeypatch, response, failure, caplog):
    attempts, catalog, clients = fake_provider(monkeypatch,response=response,failure=failure)
    assert await ai_gateway._complete_farm_manual_public("nature",authorize=authorized) is None
    assert len(attempts) == len(catalog) == len(clients) == 1
    assert PRIVATE not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("verified,endpoint", [([],ROUTE),(["paid/model"],ROUTE),([MODEL],"https://invalid.example")])
async def test_unverified_model_no_transport(monkeypatch, verified, endpoint):
    attempts,catalog,clients=fake_provider(monkeypatch,verified=verified,endpoint=endpoint)
    assert await ai_gateway._complete_farm_manual_public("nature",authorize=authorized) is None
    assert not attempts and not clients
    assert len(catalog) == (1 if endpoint == ROUTE else 0)


@pytest.mark.asyncio
async def test_commit_receipt_failure_never_dispatches(pg, monkeypatch):
    """An actual committed claim followed by lost commit acknowledgement consumes it."""
    calls = []
    async def model(theme, *, authorize):
        calls.append(theme)
        return "Тихий лес"
    monkeypatch.setattr(ai_gateway, "_complete_farm_manual_public", model)
    class LostTransaction:
        def __init__(self, transaction): self.transaction = transaction
        async def __aenter__(self): return await self.transaction.__aenter__()
        async def __aexit__(self, typ, value, tb):
            result = await self.transaction.__aexit__(typ, value, tb)
            if typ is None: raise ConnectionError("synthetic lost acknowledgement")
            return result
    class Connection:
        def __init__(self, conn): self.conn=conn
        def transaction(self): return LostTransaction(self.conn.transaction())
        def __getattr__(self, key): return getattr(self.conn, key)
    class Acquisition:
        def __init__(self): self.context=pg.acquire()
        async def __aenter__(self): return Connection(await self.context.__aenter__())
        async def __aexit__(self,*args): return await self.context.__aexit__(*args)
    with pytest.raises(LifecycleError) as err:
        await manual_ai.suggest(SimpleNamespace(acquire=Acquisition),11,data(1),authorize=authorized)
    assert err.value.status == 503 and calls == []
    assert await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims") == 1
    with pytest.raises(LifecycleError) as err:
        await manual_ai.suggest(pg,11,data(1),authorize=authorized)
    assert err.value.status == 409 and calls == []


@pytest.mark.asyncio
async def test_invalid_metadata_failure_has_no_provider_retry(monkeypatch):
    attempts, catalog, clients = fake_provider(monkeypatch)
    async def unavailable(provider):
        catalog.append("unavailable")
        raise TimeoutError(PRIVATE)
    monkeypatch.setattr(ai_providers,"verified_va_free_text_models",unavailable)
    assert await ai_gateway._complete_farm_manual_public("nature",authorize=authorized) is None
    assert catalog == ["unavailable"] and attempts == [] and clients == []
    assert ai_gateway._FARM_MANUAL_RATE_CACHE is None


@pytest.mark.asyncio
async def test_signed_entrypoint_real_gateway_claim_before_metadata(pg, monkeypatch):
    from services import mini_app_api, mini_app_resource_lifecycle, owner_sessions
    attempts, catalog, clients = fake_provider(monkeypatch)
    async def verified(provider):
        assert await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims WHERE owner_id=17") == 1
        catalog.append("verified")
        return [MODEL]
    monkeypatch.setattr(ai_providers,"verified_va_free_text_models",verified)
    monkeypatch.setattr(mini_app_api,"_bot_token",lambda: SECRET)
    monkeypatch.setattr(owner_sessions,"is_revoked",lambda sid:False)
    app=web.Application()
    mini_app_resource_lifecycle.setup_routes(app,pg)
    async with TestClient(TestServer(app)) as client:
        headers={"Authorization":"Bearer "+mini_app_auth.make_token(17,SECRET,sid="active-17")}
        a=await client.post("/api/miniapp/lifecycle/drafts/suggest",json=data(1),headers=headers)
        assert a.status == 200 and await a.json() == {"ok":True,"suggestion":"Тихий лес"}
        assert len(attempts)==len(catalog)==len(clients)==1
        assert attempts[0]["messages"] == [{"role":"user","content":manual_ai.public_prompt("nature")}]
        assert clients[0]["max_retries"] == 0 and attempts[0]["max_tokens"] == 32
        a=await client.post("/api/miniapp/lifecycle/drafts/suggest",json=data(1),headers=headers)
        assert a.status==409 and len(attempts)==1


@pytest.mark.asyncio
async def test_configured_pin_uses_authoritative_guard_and_unknown_is_closed(pg, monkeypatch):
    from services import mini_app_api, mini_app_resource_lifecycle, owner_sessions
    attempts,catalog,clients=fake_provider(monkeypatch)
    monkeypatch.setattr(mini_app_api,"_bot_token",lambda: SECRET)
    monkeypatch.setattr(owner_sessions,"is_revoked",lambda sid:False)
    await pg.execute("INSERT INTO owner_guard(owner_id,pin_hash) VALUES(17,'synthetic-configured-pin')")
    await pg.execute("INSERT INTO owner_sessions(owner_id,sid,device_fp) VALUES(17,'unconfirmed','synthetic')")
    app=web.Application()
    mini_app_resource_lifecycle.setup_routes(app,pg)
    path="/api/miniapp/lifecycle/drafts/suggest"
    async with TestClient(TestServer(app)) as client:
        def headers(sid): return {"Authorization":"Bearer "+mini_app_auth.make_token(17,SECRET,sid=sid)}
        a=await client.post(path,json=data(1),headers=headers("unconfirmed"))
        assert a.status==403 and (await a.json())["need_pin"] is True
        await pg.execute("INSERT INTO owner_sessions(owner_id,sid,device_fp,pin_ok_until) VALUES(17,'expired','synthetic',now()-interval '1 minute'),(17,'confirmed','synthetic',now()+interval '1 minute')")
        a=await client.post(path,json=data(1),headers=headers("expired"))
        assert a.status==403 and (await a.json())["need_pin"] is True
        assert not attempts and not catalog and await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims") == 0
        a=await client.post(path,json=data(1),headers=headers("confirmed"))
        assert a.status==200 and len(attempts)==1
        await pg.execute("DROP TABLE owner_guard")
        a=await client.post(path,json=data(2),headers=headers("confirmed"))
        assert a.status==503 and len(attempts)==1
        assert await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims") == 1


def _registered_security_middleware():
    """Execute the actual nested route middleware definitions, not a lookalike.

    Other app registration dependencies are outside these isolated tests.
    The production module keeps these functions inside setup_routes().
    """
    import ast
    from services import mini_app_api
    from tests.miniapp_source import api_files
    names = ("owner_revocation_middleware","write_window_middleware","json_object_body_middleware")
    candidates = []
    for source in api_files():
        module = ast.parse(source.read_text())
        for setup in module.body:
            if not isinstance(setup,ast.FunctionDef) or setup.name != "setup_routes":
                continue
            chosen = [node for node in setup.body if (isinstance(node,ast.AsyncFunctionDef) and node.name in names)
                      or (isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="_WRITE_WINDOW_EXEMPT" for t in node.targets))]
            if chosen:
                candidates.append((source,chosen))
    assert len(candidates)==1
    source,chosen = candidates[0]
    assert len(chosen)==4
    assert {node.name for node in chosen if isinstance(node,ast.AsyncFunctionDef)} == set(names)
    ns=dict(vars(mini_app_api))
    exec(compile(ast.Module(body=chosen,type_ignores=[]),str(source),"exec"),ns)
    return [ns[name] for name in names]


@pytest.mark.asyncio
async def test_production_relevant_middleware_cached_body_and_stale_proof(pg, monkeypatch):
    import time
    from services import mini_app_api, mini_app_resource_lifecycle, owner_sessions
    attempts,catalog,clients=fake_provider(monkeypatch)
    monkeypatch.setattr(mini_app_api,"_bot_token",lambda: SECRET)
    monkeypatch.setattr(owner_sessions,"is_revoked",lambda sid:sid=="revoked")
    app=web.Application(middlewares=_registered_security_middleware())
    mini_app_resource_lifecycle.setup_routes(app,pg)
    path="/api/miniapp/lifecycle/drafts/suggest"
    async with TestClient(TestServer(app)) as client:
        def headers(sid="active", stale=False):
            return {"Authorization":"Bearer "+mini_app_auth.make_token(17,SECRET,sid="active-17" if sid=="active" else sid,
                    write_until=int(time.time())+(-60 if stale else 3600)),"Content-Type":"application/json"}
        a=await client.post(path,json=data(1),headers=headers("revoked"))
        assert a.status==403 and (await a.json())["code"]=="session_revoked"
        a=await client.post(path,json=data(1),headers=headers(stale=True))
        assert a.status==401 and (await a.json())["code"]=="init_data_stale"
        a=await client.post(path,data=b'{"theme":"nature","theme":"general","request_id":"'+b'1'*32+b'"}',headers=headers())
        assert a.status==400
        async def oversized_chunks():
            yield b'{"theme":"nature","request_id":"'+b'1'*32+b'","body":"'
            yield b'x'*300+b'"}'
        a=await client.post(path,data=oversized_chunks(),headers=headers())
        assert a.status==413
        assert not attempts and not catalog and await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims")==0
        a=await client.post(path,json=data(1),headers=headers())
        assert a.status==200 and await a.json()=={"ok":True,"suggestion":"Тихий лес"}
        assert len(attempts)==1 and await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims")==1


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,expected", [("claim",403),("metadata",403),("pin",403),("unknown",503)])
async def test_authority_change_after_claim_or_public_metadata_no_inference(pg, monkeypatch, stage, expected):
    from services import mini_app_api, mini_app_resource_lifecycle, owner_sessions
    attempts,catalog,clients=fake_provider(monkeypatch)
    revoked=False
    monkeypatch.setattr(mini_app_api,"_bot_token",lambda:SECRET)
    monkeypatch.setattr(owner_sessions,"is_revoked",lambda sid:revoked)
    original=manual_ai._reserve
    async def reserve(pool,uid,nonce):
        nonlocal revoked
        await original(pool,uid,nonce)
        if stage=="claim": revoked=True
    async def verified(provider):
        nonlocal revoked
        catalog.append("verified")
        if stage=="metadata": revoked=True
        if stage=="pin": await pg.execute("INSERT INTO owner_guard(owner_id,pin_hash) VALUES(17,'synthetic-pin')")
        if stage=="unknown": await pg.execute("DROP TABLE owner_guard")
        return [MODEL]
    monkeypatch.setattr(manual_ai,"_reserve",reserve)
    monkeypatch.setattr(ai_providers,"verified_va_free_text_models",verified)
    app=web.Application()
    mini_app_resource_lifecycle.setup_routes(app,pg)
    path="/api/miniapp/lifecycle/drafts/suggest"
    async with TestClient(TestServer(app)) as client:
        headers={"Authorization":"Bearer "+mini_app_auth.make_token(17,SECRET,sid="active-17")}
        a=await client.post(path,json=data(1),headers=headers)
        assert a.status==expected
        if stage=="pin": assert (await a.json())["need_pin"] is True
        assert not attempts and not clients
        assert len(catalog)==(0 if stage=="claim" else 1)
        assert await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims")==1
        revoked=False
        if stage=="pin": await pg.execute("DELETE FROM owner_guard WHERE owner_id=17")
        if stage=="unknown": await pg.execute("CREATE TABLE owner_guard(owner_id BIGINT PRIMARY KEY,pin_hash TEXT)")
        a=await client.post(path,json=data(1),headers=headers)
        assert a.status==409 and not attempts
        assert await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims")==1


@pytest.mark.asyncio
async def test_db_current_sid_denies_stale_process_cache_and_legacy(pg, monkeypatch):
    from services import mini_app_api, mini_app_resource_lifecycle, owner_sessions
    attempts,catalog,clients=fake_provider(monkeypatch)
    monkeypatch.setattr(mini_app_api,"_bot_token",lambda:SECRET)
    monkeypatch.setattr(owner_sessions,"is_revoked",lambda sid:False)  # stale worker cache
    await pg.execute("INSERT INTO owner_sessions(owner_id,sid,device_fp,revoked_at) VALUES(17,'db-revoked','synthetic',now())")
    app=web.Application()
    mini_app_resource_lifecycle.setup_routes(app,pg)
    path="/api/miniapp/lifecycle/drafts/suggest"
    async with TestClient(TestServer(app)) as client:
        def headers(sid): return {"Authorization":"Bearer "+mini_app_auth.make_token(17,SECRET,sid=sid)}
        for sid in ("db-revoked","absent","active-11",None):
            a=await client.post(path,json=data(1),headers=headers(sid))
            assert a.status==403
            assert (await a.json())["code"] == ("session_required" if sid is None else "session_revoked")
        assert not attempts and not catalog and await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims")==0
        await pg.execute("DROP TABLE owner_sessions")
        a=await client.post(path,json=data(1),headers=headers("active-17"))
        assert a.status==503 and not attempts and not catalog
        assert await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims")==0


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,expected",[("claim",403),("metadata",403),("unknown",503)])
async def test_db_revocation_after_claim_or_metadata_with_stale_cache(pg,monkeypatch,stage,expected):
    from services import mini_app_api, mini_app_resource_lifecycle, owner_sessions
    attempts,catalog,clients=fake_provider(monkeypatch)
    monkeypatch.setattr(mini_app_api,"_bot_token",lambda:SECRET)
    monkeypatch.setattr(owner_sessions,"is_revoked",lambda sid:False)
    original=manual_ai._reserve
    async def reserve(pool,uid,nonce):
        await original(pool,uid,nonce)
        if stage=="claim": await pg.execute("UPDATE owner_sessions SET revoked_at=now() WHERE sid='active-17'")
    async def verified(provider):
        catalog.append("verified")
        if stage=="metadata": await pg.execute("UPDATE owner_sessions SET revoked_at=now() WHERE sid='active-17'")
        if stage=="unknown": await pg.execute("DROP TABLE owner_sessions")
        return [MODEL]
    monkeypatch.setattr(manual_ai,"_reserve",reserve)
    monkeypatch.setattr(ai_providers,"verified_va_free_text_models",verified)
    app=web.Application()
    mini_app_resource_lifecycle.setup_routes(app,pg)
    path="/api/miniapp/lifecycle/drafts/suggest"
    async with TestClient(TestServer(app)) as client:
        headers={"Authorization":"Bearer "+mini_app_auth.make_token(17,SECRET,sid="active-17")}
        a=await client.post(path,json=data(1),headers=headers)
        assert a.status==expected and not attempts and not clients
        assert len(catalog)==(0 if stage=="claim" else 1)
        assert await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims")==1
        if stage=="unknown":
            await pg.execute((Path(__file__).resolve().parents[1]/"schema_v380_owner_sessions.sql").read_text())
            await pg.execute("INSERT INTO owner_sessions(owner_id,sid,device_fp) VALUES(17,'active-17','synthetic')")
        else: await pg.execute("UPDATE owner_sessions SET revoked_at=NULL WHERE sid='active-17'")
        a=await client.post(path,json=data(1),headers=headers)
        assert a.status==409 and not attempts


@pytest.mark.asyncio
@pytest.mark.parametrize("failure",["state","confirmation"])
async def test_manual_pin_query_failure_is_redacted_and_closed(pg,monkeypatch,caplog,failure):
    from services import mini_app_api, mini_app_resource_lifecycle, owner_sessions
    attempts,catalog,clients=fake_provider(monkeypatch)
    monkeypatch.setattr(mini_app_api,"_bot_token",lambda:SECRET)
    monkeypatch.setattr(owner_sessions,"is_revoked",lambda sid:False)
    await pg.execute("INSERT INTO owner_guard(owner_id,pin_hash) VALUES(17,'synthetic-pin')")
    class BrokenConfirmation:
        async def fetchrow(self,sql,*args):
            if failure=="state" and "failed_attempts" in sql:
                raise RuntimeError(PRIVATE)
            return await pg.fetchrow(sql,*args)
        async def fetchval(self,sql,*args):
            if failure=="confirmation" and "pin_ok_until > now()" in sql:
                raise RuntimeError(PRIVATE)
            return await pg.fetchval(sql,*args)
        def __getattr__(self,key): return getattr(pg,key)
    app=web.Application()
    mini_app_resource_lifecycle.setup_routes(app,BrokenConfirmation())
    async with TestClient(TestServer(app)) as client:
        headers={"Authorization":"Bearer "+mini_app_auth.make_token(17,SECRET,sid="active-17")}
        a=await client.post("/api/miniapp/lifecycle/drafts/suggest",json=data(1),headers=headers)
        assert a.status==403 and (await a.json())["need_pin"] is True
    assert not attempts and not catalog and await pg.fetchval("SELECT count(*) FROM farm_manual_ai_claims")==0
    expected="owner_guard: PIN state unavailable" if failure=="state" else "owner_guard: PIN confirmation unavailable"
    assert expected in caplog.messages
    assert PRIVATE not in caplog.text
    assert not any("owner=17" in m for m in caplog.messages)


@pytest.mark.asyncio
async def test_redacted_pin_context_is_task_local_and_resets(pg,caplog):
    from services import owner_guard
    await pg.execute("INSERT INTO owner_guard(owner_id,pin_hash) VALUES(17,'synthetic-pin'),(18,'synthetic-pin')")
    class BrokenConfirmation:
        async def fetchrow(self,sql,*args): return await pg.fetchrow(sql,*args)
        async def fetchval(self,sql,*args):
            await asyncio.sleep(0)
            raise RuntimeError("SYNTHETIC_FAILURE_"+str(args[0]))
    pool=BrokenConfirmation()
    async def redacted():
        with owner_guard.redacted_failure_logs():
            return await owner_guard.guard_dangerous(pool,17,"active-17",mandatory=True)
    a,b=await asyncio.gather(redacted(),owner_guard.guard_dangerous(pool,18,"active-18",mandatory=True))
    assert a==b=={"allowed":False,"need_pin":True}
    assert "owner_guard: PIN confirmation unavailable" in caplog.messages
    assert "SYNTHETIC_FAILURE_17" not in caplog.text and "SYNTHETIC_FAILURE_18" in caplog.text
    caplog.clear()
    assert await owner_guard.guard_dangerous(pool,17,"active-17",mandatory=True)==a
    assert "SYNTHETIC_FAILURE_17" in caplog.text  # exact legacy context, synthetic only
