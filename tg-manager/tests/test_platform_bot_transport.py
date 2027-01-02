"""The configured platform bot must never compete with managed ingestion."""
from __future__ import annotations

from types import SimpleNamespace
import pytest

BOT=9917712
OTHER=9917713
TOKEN=f'{BOT}:synthetic-test-token'
OTHER_TOKEN=f'{OTHER}:synthetic-test-token'
BASE='https://fixture.up.railway.app'

@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv('MANAGER_BOT_TOKEN',TOKEN)
    monkeypatch.setenv('PUBLIC_BASE_URL',BASE)
    monkeypatch.setenv('RAILWAY_PUBLIC_DOMAIN','fixture.up.railway.app')
    monkeypatch.delenv('WEBHOOK_URL',raising=False)
    monkeypatch.delenv('MANAGED_BOTS_DELIVERY',raising=False)
    from services import token_vault
    monkeypatch.setattr(token_vault,'decrypt_token',lambda s:s)

@pytest.mark.asyncio
async def test_managed_reconciliation_never_claims_primary(monkeypatch):
    from services import managed_bot_webhooks as M, bot_api
    calls=[]; flags=[]
    class Pool:
        async def fetch(self,q,*args):
            return ([{'bot_id':BOT,'token':TOKEN},{'bot_id':OTHER,'token':OTHER_TOKEN}]
                    if 'ORDER BY bot_id' in q else [])
        async def execute(self,q,*args): flags.append(args)
    async def call(http,token,method,**kw):
        calls.append((token,method));return {'ok':True,'result':True}
    monkeypatch.setattr(bot_api,'_call',call)
    await M.sync(Pool(),None)
    assert calls==[(OTHER_TOKEN,'setWebhook')]
    assert all(row[0]!=BOT for row in flags)

@pytest.mark.asyncio
async def test_managed_ingress_never_reads_primary_record():
    from aiohttp import web
    from aiohttp.test_utils import TestClient,TestServer
    from services import managed_bot_webhooks as M
    class Pool:
        async def fetchrow(self,*args):
            pytest.fail('primary managed route must not read token or process update')
    app=web.Application();M.add_routes(app,Pool(),main_bot=SimpleNamespace(id=BOT))
    async with TestClient(TestServer(app)) as client:
        resp=await client.post(f'/tgbot/hook/{BOT}',json={},headers={'X-Telegram-Bot-Api-Secret-Token':'0'*64})
        assert resp.status==503

@pytest.mark.asyncio
async def test_managed_polling_never_reads_primary_update():
    from services import auto_responder as A
    from database import db
    async def forbid(*args,**kwargs): pytest.fail('primary managed polling requested private updates')
    # No configured Telegram calls or database reads by the competing pipeline.
    with pytest.MonkeyPatch.context() as m:
        m.setattr(db,'get_update_offset',forbid)
        await A._process_bot(object(),None,BOT,TOKEN,SimpleNamespace(id=BOT))

@pytest.mark.asyncio
async def test_managed_api_denies_primary_transport_before_http():
    from services import bot_api as A
    class Never:
        def post(self,*args,**kwargs): pytest.fail('primary transport reached managed HTTP')
    for method in ('getUpdates','setWebhook','deleteWebhook'):
        result=await A._call(Never(),TOKEN,method)
        assert result['ok'] is False

@pytest.mark.asyncio
@pytest.mark.parametrize('mode,urls,recorded,ack,expected,deleted',[
    ('polling',[''],False,True,True,False),
    ('polling',[BASE+f'/tgbot/hook/{BOT}']*2+[''],True,True,True,True),
    ('polling',['https://other.example/hook'],True,True,False,False),
    ('polling',[BASE+f'/tgbot/hook/{OTHER}'],True,True,False,False),
    ('polling',[BASE+f'/tgbot/hook/{BOT}'],False,True,False,False),
    ('polling',[BASE+f'/tgbot/hook/{BOT}','https://other.example/hook'],True,True,False,False),
    ('polling',[BASE+f'/tgbot/hook/{BOT}']*2,True,False,False,True),
    ('polling',[BASE+f'/tgbot/hook/{BOT}']*3,True,True,False,True),
    ('webhook',[],True,True,False,False),
])
async def test_primary_recovery_requires_own_exact_recorded_webhook(monkeypatch,mode,urls,recorded,ack,expected,deleted):
    from services.platform_bot_transport import prepare_primary_polling
    if mode=='webhook': monkeypatch.setenv('WEBHOOK_URL',BASE+'/webhook')
    queue=list(urls); actions=[]
    class Bot:
        id=BOT
        async def get_webhook_info(self):
            return SimpleNamespace(url=queue.pop(0))
        async def delete_webhook(self,**kw):
            actions.append(kw);return ack
    class Pool:
        async def fetchval(self,sql,*args):
            assert args==(BOT,) and 'use_webhook' in sql
            return recorded
    assert await prepare_primary_polling(Pool(),Bot()) is expected
    assert actions==([{'drop_pending_updates':False}] if deleted else [])
    assert queue==[]

@pytest.mark.asyncio
async def test_healer_never_mutates_primary(monkeypatch):
    from services import bot_healer as H,bot_api
    async def rows(_): return [{'bot_id':BOT,'token':TOKEN,'added_by':1}]
    async def forbid(*a,**kw): pytest.fail('managed healer touched primary')
    monkeypatch.setattr(H,'_broken_conflict_bots',rows)
    monkeypatch.setattr(bot_api,'get_webhook_info',forbid)
    monkeypatch.setattr(bot_api,'delete_webhook',forbid)
    assert await H.heal_broken_bots(object(),None)==0

@pytest.mark.asyncio
async def test_manual_scanner_does_not_fetch_primary_updates():
    from services import bot_api as A
    class Never:
        def post(self,*a,**kw): pytest.fail('manual scan reached primary HTTP')
    for fn in (A.fetch_updates,A.scan_all_users):
        with pytest.raises(A.UpdatesUnavailable,match='основной диспетчер'):
            await fn(Never(),TOKEN)

@pytest.mark.asyncio
async def test_primary_recovery_after_soft_delete_with_real_postgres(monkeypatch):
    import os
    import asyncpg
    from services import managed_bot_webhooks as M, bot_api
    from services.platform_bot_transport import prepare_primary_polling
    dsn=os.getenv('INFRAGRAM_TEST_DSN')
    if not dsn: pytest.skip('requires disposable PostgreSQL')
    pool=await asyncpg.connect(dsn)
    calls=[]
    async def call(http,token,method,**kw):
        calls.append((token,method));return {'ok':True,'result':True}
    monkeypatch.setattr(bot_api,'_call',call)
    try:
        # Reconciliation deliberately scans the whole table. Keep the real
        # PostgreSQL schema in a connection-local table so earlier test fixtures
        # cannot be registered or have their flags changed. Explicit id avoids
        # consuming a shared sequence from the copied column default.
        await pool.execute('CREATE TEMP TABLE managed_bots (LIKE public.managed_bots INCLUDING ALL)')
        for row_id,(bot_id,token) in enumerate(((BOT,TOKEN),(OTHER,OTHER_TOKEN)),1):
            await pool.execute('INSERT INTO managed_bots(id,bot_id,token,username,added_by,is_active,use_webhook) VALUES($1,$2,$3,$4,998881,TRUE,FALSE)',row_id,bot_id,token,f'fixture_{bot_id}')
        await M.sync(pool,None)
        # Общая тестовая база держит боты других тестов: смотрим только свои.
        assert [c for c in calls if c[0] in (TOKEN,OTHER_TOKEN)]==[(OTHER_TOKEN,'setWebhook')]
        assert await pool.fetchval('SELECT use_webhook FROM managed_bots WHERE bot_id=$1',BOT) is False
        assert await pool.fetchval('SELECT use_webhook FROM managed_bots WHERE bot_id=$1',OTHER) is True
        # A historical managed webhook receipt remains after the UI hides a row.
        await pool.execute('UPDATE managed_bots SET use_webhook=true,is_active=false,deleted_at=now() WHERE bot_id=$1',BOT)
        urls=[BASE+f'/tgbot/hook/{BOT}']*2+[''];actions=[]
        class Bot:
            id=BOT
            async def get_webhook_info(self):return SimpleNamespace(url=urls.pop(0))
            async def delete_webhook(self,**kwargs):actions.append(kwargs);return True
        assert await prepare_primary_polling(pool,Bot()) is True
        assert actions==[{'drop_pending_updates':False}]
        assert await pool.fetchval('SELECT deleted_at IS NOT NULL FROM managed_bots WHERE bot_id=$1',BOT) is True
    finally:
        await pool.close()
