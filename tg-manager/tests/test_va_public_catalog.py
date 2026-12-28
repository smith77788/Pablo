"""VA fixed public catalogue and actual publish/worker entrypoint controls."""
from __future__ import annotations

import asyncio
import io
import json
import os
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from PIL import Image
from services import ai_gateway, ai_providers, va_catalog, va_image
from services.ai_providers import AiProvider
from tests.va_public_catalog_fixture import response, catalog

ROUTE = ai_providers.OPENROUTER_DEFAULT_BASE_URL
MODEL = "~z-ai/glm-latest:free"
PRIVATE = "PRIVATE_CANARY_NOT_FOR_PROVIDER"
POST = "Подробная аналитика и метрики отчёт за день. " + PRIVATE


def _provider(name="openrouter",base=ROUTE,models=None):
    return AiProvider(name,"synthetic",base,models or [MODEL])

def _row(mid=MODEL,**price):
    return {"id":mid,"architecture":{"output_modalities":["text"]},
            "pricing":{"prompt":"0","completion":"0",**price}}


def test_zero_rate_text_catalog_fails_closed():
    candidates = [_row(),_row("paid/model",prompt="0"),_row("mixed/model:free",completion="0.01"),
                  _row("bad/model:free",request="NaN"),{"id":"missing/model:free"},
                  {"id":"image/model:free","architecture":{"output_modalities":["image"]},
                   "pricing":{"prompt":"0","completion":"0","request":"0"}}]
    assert ai_providers.zero_rate_text_catalog(candidates) == [MODEL]


@pytest.mark.asyncio
async def test_wrong_provider_no_catalog_network(monkeypatch):
    import aiohttp
    def forbid(*a,**k):
        raise AssertionError("external contact forbidden")
    monkeypatch.setattr(aiohttp,"ClientSession",forbid)
    assert await ai_providers.verified_va_free_text_models(_provider("groq")) == []
    assert await ai_providers.verified_va_free_text_models(_provider(base="https://example.invalid/v1")) == []


@pytest.mark.asyncio
async def test_catalog_fetch_uses_public_official_route_zero_rate_and_no_redirect(monkeypatch):
    import aiohttp
    seen=[]
    class Content:
        async def iter_chunked(self,n):
            yield json.dumps({"data":[_row(),_row("paid/model:free",request="1")]}).encode()
    class Resp:
        status=200
        content=Content()
        async def __aenter__(self):return self
        async def __aexit__(self,*a):return False
    class Session:
        def __init__(self,**kw):assert kw=={"trust_env":False}
        async def __aenter__(self):return self
        async def __aexit__(self,*a):return False
        def get(self,url,**kw):
            seen.append((url,kw))
            return Resp()
    monkeypatch.setattr(aiohttp,"ClientSession",Session)
    assert await ai_providers.verified_va_free_text_models(_provider()) == [MODEL]
    assert seen[0][0] == ROUTE+"/models" and seen[0][1]["allow_redirects"] is False
    assert "headers" not in seen[0][1]  # no key for public metadata


def _fake_gateway(monkeypatch, *, quota=None, raw=None):
    import openai
    from services import llm_gate,llm_share
    sent=[]
    monkeypatch.setattr(ai_providers,"configured_providers",
                        lambda:[_provider("groq"),_provider(models=["paid/model",MODEL])])
    async def free(p):
        assert p.name=="openrouter" and p.base_url==ROUTE
        return [MODEL]
    monkeypatch.setattr(ai_providers,"verified_va_free_text_models",free)
    monkeypatch.setattr(llm_share,"_pool",lambda:object())
    async def refusal(*a,**k):return quota
    async def none(*a,**k):return None
    monkeypatch.setattr(llm_share,"refusal",refusal)
    monkeypatch.setattr(llm_share,"note",none)
    for name in ("model_retired","blocked_until","note_ok","note_call","note_limit","note_retired"):
        monkeypatch.setattr(llm_gate,name,none)
    class Http:
        def __init__(self,**kw):
            assert kw["follow_redirects"] is False and kw["trust_env"] is False
        async def __aenter__(self):return self
        async def __aexit__(self,*a):return False
    class Client:
        def __init__(self,**kw):
            assert kw["base_url"]==ROUTE and kw["max_retries"]==0
            assert isinstance(kw["http_client"], Http)
            self.chat=SimpleNamespace(completions=SimpleNamespace(with_streaming_response=self))
        async def __aenter__(self):return self
        async def __aexit__(self,*a):return False
        def create(self,**kw):
            sent.append(kw)
            return self
        async def iter_bytes(self,chunk_size):
            assert chunk_size==16384
            yield json.dumps({"choices":[{"finish_reason":"stop",
                "message":{"content":response() if raw is None else raw}}]}).encode()
    monkeypatch.setattr(openai,"DefaultAsyncHttpxClient",Http)
    monkeypatch.setattr(openai,"AsyncOpenAI",Client)
    async def forbid(*a,**kw):raise AssertionError("fallback forbidden")
    monkeypatch.setattr(ai_gateway,"_try_claude",forbid)
    monkeypatch.setattr(ai_gateway,"_try_openai_compatible",forbid)
    return sent


@pytest.mark.asyncio
async def test_sdk_owns_compatible_transport_class():
    """Actual installed SDK constructor only; never sends a network request."""
    from openai import AsyncOpenAI, DefaultAsyncHttpxClient

    async with DefaultAsyncHttpxClient(follow_redirects=False, trust_env=False, timeout=12.0) as http:
        async with AsyncOpenAI(api_key="synthetic-not-real", base_url=ROUTE,
                               http_client=http, max_retries=0, timeout=12.0) as sdk:
            assert sdk._client is http
            assert sdk.max_retries == 0 and http.follow_redirects is False and http.trust_env is False
        assert http.is_closed


@pytest.mark.asyncio
async def test_real_gateway_only_fixed_public_batch(monkeypatch):
    sent=_fake_gateway(monkeypatch)
    assert await ai_gateway.complete(PRIVATE,system=va_catalog.SYSTEM,va_public_catalog=True) is None
    assert not sent
    assert await va_image.decide_illustration()
    assert len(sent)==1 and sent[0]["model"]==MODEL
    assert sent[0]["messages"]==[{"role":"system","content":va_catalog.SYSTEM},
                                  {"role":"user","content":va_catalog.PUBLIC_BATCH}]
    assert PRIVATE not in repr(sent)


@pytest.mark.asyncio
async def test_real_gateway_quota_has_no_provider_call(monkeypatch):
    sent=_fake_gateway(monkeypatch,quota="quota")
    assert await va_image.decide_illustration() is None
    assert not sent


@pytest.mark.asyncio
async def test_gateway_rejects_oversized_model_response(monkeypatch):
    sent=_fake_gateway(monkeypatch,raw="x"*150000)
    assert await va_image.decide_illustration() is None
    assert len(sent)==1


@pytest.mark.parametrize("case",["url","duplicate","oversize","malformed","ambiguous"])
def test_strict_scene_and_local_selection(case):
    raw=response()
    if case=="url":
        d=catalog();d["scenes"]["community"]["shapes"][0]["fill"]="https://example.invalid"
        raw=json.dumps(d)
    elif case=="duplicate":
        raw='{"version":1,"version":1,"scenes":{}}'
    elif case=="oversize":
        raw="a"*32769
    elif case=="malformed":
        raw='{"version":NaN}'
    else:
        assert va_catalog.select_local("analytics metrics knowledge guide",cache_ready=True).kind=="none"
        return
    with pytest.raises(va_catalog.InvalidScene):va_catalog.parse_batch(raw)


@pytest.mark.asyncio
async def test_render_receipt_throttled_and_logging_failure_is_nonfatal(monkeypatch,caplog):
    raw=va_catalog.normalize(response())
    async def load(_pool):return raw
    monkeypatch.setattr(va_catalog,"_load",load)
    # Fake only this module's clock, not global asyncio time.
    tick=[10.0]
    monkeypatch.setattr(va_catalog,"time",SimpleNamespace(monotonic=lambda:tick[0]),raising=False)
    monkeypatch.setattr(va_catalog,"_render_receipt_at",None,raising=False)
    caplog.set_level("INFO",logger=va_catalog.__name__)
    event="va_public_catalog_rendered version=1 scene_count=1"
    token=await va_catalog.token_for(None,"analytics")
    assert await va_catalog.resolve_bytes(None,"v1:"+"a"*64+":analytics") is None
    assert not caplog.messages.count(event)
    assert await va_catalog.resolve_bytes(None,token)
    assert await va_catalog.resolve_bytes(None,token)
    assert caplog.messages.count(event)==1
    tick[0]+=301
    assert await va_catalog.resolve_bytes(None,token)
    assert caplog.messages.count(event)==2
    tick[0]+=301
    def broken_log(*a,**kw):raise RuntimeError("synthetic log failure")
    monkeypatch.setattr(va_catalog.log,"info",broken_log)
    assert await va_catalog.resolve_bytes(None,token)


@pytest.mark.asyncio
async def test_commit_receipt_not_emitted_on_write_error(monkeypatch,caplog):
    class Pool:
        async def fetchval(self,*a,**kw):return True
        async def execute(self,*a,**kw):raise RuntimeError("synthetic DB write failure")
    async def valid():return response()
    monkeypatch.setattr(va_image,"decide_illustration",valid)
    caplog.set_level("INFO",logger=va_catalog.__name__)
    assert not await va_catalog.refresh_due(Pool())
    assert not any(m.startswith("va_public_catalog_refresh_committed") for m in caplog.messages)


@pytest.mark.asyncio
async def test_pg_runner_publish_worker_valid_stale_and_legacy(monkeypatch, caplog):
    """Real SQL + actual VA run_once, publish and driver entrypoints; fake external worlds."""
    import asyncpg
    from services import channel_admin as ca, channel_admin_runner as runner
    from services import channel_checkup, operation_bus, va_bot_door, va_control, va_links, va_media, va_references
    from services import op_worker
    from services.op_drivers import broadcast, bot_channel
    caplog.set_level("INFO", logger=va_catalog.__name__)
    monkeypatch.setattr(va_catalog,"_render_receipt_at",None,raising=False)
    dsn=os.getenv("INFRAGRAM_TEST_DSN","")
    if not dsn:
        pytest.skip("isolated Postgres DSN required")
    # Unique schema only; no production or shared tables are touched.
    schema="va_catalog_test_"+uuid.uuid4().hex
    conn=await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    pool=await asyncpg.create_pool(dsn,min_size=1,max_size=4,server_settings={"search_path":schema})
    try:
        await pool.execute("CREATE TABLE platform_settings(key text PRIMARY KEY,value text NOT NULL,"
                           "updated_at timestamptz DEFAULT now());"
                           "CREATE TABLE va_channel_admin(enabled boolean); INSERT INTO va_channel_admin VALUES(true);"
                           "CREATE TABLE va_admin_drafts(status text,decided_at timestamptz,created_at timestamptz);")
        sent=_fake_gateway(monkeypatch)
        async def zero(*a,**k):return 0
        async def none(*a,**k):return None
        async def empty(*a,**k):return []
        async def yes(*a,**k):return True
        async def news(*a,**k):return {"scanned":0,"drafts":0}
        monkeypatch.setattr(runner,"_rows",empty)
        monkeypatch.setattr(runner,"_scan_live_news",news)
        monkeypatch.setattr(runner,"_prewrite_pass",zero)
        monkeypatch.setattr(runner,"_daily_reports",zero)
        monkeypatch.setattr(channel_checkup,"tick",none)
        monkeypatch.setattr(va_references,"refresh_due",zero)
        # Multiple replicas/ticks: atomic claim creates exactly one public batch.
        await asyncio.gather(runner.run_once(pool,None),runner.run_once(pool,None))
        assert len(sent)==1
        committed="va_public_catalog_refresh_committed version=1 scene_count=4"
        rendered="va_public_catalog_rendered version=1 scene_count=1"
        assert caplog.messages.count(committed)==1
        assert await va_catalog.token_for(pool,"analytics")
        captured=[]
        async def submit(pool,owner,kind,params,**kw):
            captured.append(dict(params));return 555
        async def row(*a,**k):return {"title":"Synthetic"}
        async def link(pool,owner,channel,text,pillar):return text,None
        monkeypatch.setattr(ca,"channel_row",row)
        monkeypatch.setattr(va_control,"eligible_accounts",empty)
        monkeypatch.setattr(va_bot_door,"ready",yes)
        monkeypatch.setattr(va_links,"prepare",link)
        monkeypatch.setattr(va_media,"get_photo",none)
        monkeypatch.setattr(va_media,"choose_photo",none)
        monkeypatch.setattr(va_references,"list_refs",empty)
        monkeypatch.setattr(operation_bus,"submit",submit)
        await ca.publish(pool,7,8,POST,"аналитика")
        assert len(captured)==1 and captured[0]["media_catalog_token"].endswith(":analytics")
        assert "media_prompt" not in captured[0] and "require_media" not in captured[0]
        assert len(sent)==1
        # Actual worker driver through existing via_bot delivery boundary; no Telegram call.
        delivered=[]
        async def deliver(pool,bot,op,owner,channel,text,*,photo=None,pillar=None):
            delivered.append((text,photo));return {"status":"done"}
        async def raster(*a,**kw):raise AssertionError("VA raster transport forbidden")
        monkeypatch.setattr(op_worker,"_review_queued_publication_copy",none)
        monkeypatch.setattr(bot_channel,"_deliver_by_bot",deliver)
        monkeypatch.setattr(va_image,"generate_image_bytes",raster)
        assert (await broadcast._exec_mass_publish(pool,None,555,7,captured[0]))["status"]=="done"
        with Image.open(io.BytesIO(delivered[-1][1])) as img:assert img.size==(960,540)
        assert caplog.messages.count(rendered)==1
        assert len(sent)==1
        old=dict(captured[0]);old.pop("media_catalog_token");old["media_prompt"]=PRIVATE
        assert (await broadcast._exec_mass_publish(pool,None,556,7,old))["status"]=="done"
        assert delivered[-1][1] is None
        # Existing authorized reference first, avoiding local raster even when token valid.
        ref=dict(captured[0],media_ref_from=["@synthetic"])
        async def reference(*a,**kw):return b"synthetic-reference"
        monkeypatch.setattr(op_worker,"_reference_media_bytes",reference)
        assert (await broadcast._exec_mass_publish(pool,None,557,7,ref))["status"]=="done"
        assert delivered[-1][1]==b"synthetic-reference"
        # Failed new batch cannot replace old catalog; expiration renders nothing.
        original_token=await va_catalog.token_for(pool,"analytics")
        await pool.execute("UPDATE platform_settings SET updated_at=now()-interval '25 hours' WHERE key=$1",
                           va_catalog.CLAIM_KEY)
        invalid_calls=_fake_gateway(monkeypatch,raw="malformed")
        await runner.run_once(pool,None)
        assert len(invalid_calls)==1 and await va_catalog.token_for(pool,"analytics")==original_token
        assert caplog.messages.count(committed)==1
        # A valid response with a retired claim must not emit a success receipt.
        await pool.execute("UPDATE platform_settings SET updated_at=now()-interval '25 hours' WHERE key=$1",
                           va_catalog.CLAIM_KEY)
        async def lost_claim():
            await pool.execute("UPDATE platform_settings SET updated_at=clock_timestamp()+interval '1 second' WHERE key=$1",
                               va_catalog.CLAIM_KEY)
            return response()
        with monkeypatch.context() as patch:
            patch.setattr(va_image,"decide_illustration",lost_claim)
            assert not await va_catalog.refresh_due(pool)
        assert caplog.messages.count(committed)==1
        assert await va_catalog.token_for(pool,"analytics")==original_token
        await pool.execute("UPDATE platform_settings SET updated_at=now()-interval '25 hours' WHERE key=$1",
                           va_catalog.CLAIM_KEY)
        quota_calls=_fake_gateway(monkeypatch,quota="quota")
        await runner.run_once(pool,None)
        assert not quota_calls and await va_catalog.token_for(pool,"analytics")
        assert caplog.messages.count(committed)==1
        await pool.execute("UPDATE platform_settings SET updated_at=now()-interval '8 days' WHERE key=$1",
                           va_catalog.CACHE_KEY)
        assert (await broadcast._exec_mass_publish(pool,None,558,7,captured[0]))["status"]=="done"
        assert delivered[-1][1] is None
        assert caplog.messages.count(rendered)==1
        assert PRIVATE not in "\n".join(m for m in caplog.messages if m.startswith("va_public_catalog_"))
        # No cache/quota must not delay or prevent manual VA publication.
        await ca.publish(pool,7,8,POST,"аналитика")
        assert "media_catalog_token" not in captured[-1] and "media_prompt" not in captured[-1]
        async def cache_error(*a,**kw):raise RuntimeError("cache unreachable")
        async def approved_refs(*a,**kw):return [{"username":"@synthetic"}]
        monkeypatch.setattr(va_catalog,"token_for",cache_error)
        monkeypatch.setattr(va_references,"list_refs",approved_refs)
        await ca.publish(pool,7,8,POST,"аналитика")
        assert captured[-1]["media_ref_from"]==["@synthetic"]
        assert "media_catalog_token" not in captured[-1]
        async def approved_photo(*a,**kw):return {"file_id":"synthetic-approved"}
        monkeypatch.setattr(va_media,"get_photo",approved_photo)
        await ca.publish(pool,7,8,POST,"аналитика",media_id=123)
        assert captured[-1]["media_file_id"]=="synthetic-approved"
        assert captured[-1]["require_media"] is True and "media_catalog_token" not in captured[-1]
    finally:
        await pool.close()
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()
