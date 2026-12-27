"""Synthetic private Inbox material must never enter external AI providers."""
import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import ai_gateway, ai_inbox_assist as ia, mini_app_api, owner_sessions, unified_inbox
from services import crm_promises, bot_sales_persona
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

SECRET = 'SYNTHETIC_PRIVATE_INBOX_ADDRESS_123'
SIGNING = '100000:fixture-signing-key-no-real-telegram'
MSGS = [{'direction': 'out', 'text': 'Здравствуйте'},
        {'direction': 'in', 'text': 'Сколько стоит платье? ' + SECRET, 'account_id': 11}]
FAQS = [{'question': 'Сколько стоит платье?', 'answer': 'Проверочная цена из базы'}]


def _deny_model(monkeypatch):
    def forbidden(*a, **kw):
        raise AssertionError('private context must not reach model prompt or gateway')
    monkeypatch.setattr(ai_gateway, 'local_model_available', lambda: False)
    monkeypatch.setattr(ia, '_transcript', forbidden)
    monkeypatch.setattr(ai_gateway, 'chat', forbidden)
    monkeypatch.setattr(ai_gateway, 'complete', forbidden)
    return forbidden


@pytest.mark.parametrize('availability', [False, None, 'unknown', RuntimeError(SECRET)])
def test_rules_before_private_prompt_when_local_unavailable(monkeypatch, availability, caplog):
    _deny_model(monkeypatch)
    def readiness():
        if isinstance(availability, Exception):
            raise availability
        return availability
    monkeypatch.setattr(ai_gateway, 'local_model_available', readiness)
    intent = asyncio.run(ia.classify(MSGS, owner_id=42))
    draft = asyncio.run(ia.draft_reply(MSGS, owner_id=42, business=SECRET,
                                      persona=SECRET, strategy=SECRET, knowledge={'faqs': FAQS}))
    summary = asyncio.run(ia.summarize(MSGS, owner_id=42))
    assert intent == {'intent': 'price', 'label': 'Спрашивает цену', 'by': 'rules'}
    assert draft['draft'] == FAQS[0]['answer'] and draft['by'] == 'rules'
    assert 'Локальная модель' in draft['note'] and draft['privacy_blocked'] is True
    assert SECRET not in draft['draft'] and 'persona' not in draft
    assert summary['by'] == 'rules' and summary['privacy_blocked'] is True
    assert SECRET in summary['summary'] and 'Локальная модель' in summary['note']
    assert SECRET not in caplog.text


def test_future_local_capability_does_not_permit_external_fallback(monkeypatch):
    seen = []
    monkeypatch.setattr(ai_gateway, 'local_model_available', lambda: True)
    async def complete(prompt, **kw):
        assert kw['local_only'] is True and kw['owner_id'] == 42
        assert SECRET in prompt
        seen.append('classify')
        return None
    async def chat(messages, **kw):
        assert kw['local_only'] is True and kw['owner_id'] == 42
        assert SECRET in messages[1]['content']
        seen.append(kw['task'])
        return ai_gateway.AiReply(privacy_blocked=True)
    monkeypatch.setattr(ai_gateway, 'complete', complete)
    monkeypatch.setattr(ai_gateway, 'chat', chat)
    assert asyncio.run(ia.classify(MSGS, owner_id=42))['by'] == 'rules'
    assert asyncio.run(ia.draft_reply(MSGS, owner_id=42))['privacy_blocked']
    assert asyncio.run(ia.summarize(MSGS, owner_id=42))['privacy_blocked']
    assert seen == ['classify', ai_gateway.TASK_ASSISTANT, ai_gateway.TASK_BACKGROUND]


def test_signed_inbox_entrypoints_keep_local_rules_and_owner_scope(monkeypatch, caplog):
    forbidden = _deny_model(monkeypatch)
    monkeypatch.setattr(mini_app_api, '_bot_token', lambda: SIGNING)
    monkeypatch.setattr(owner_sessions, '_REVOKED', {'revoked'})
    monkeypatch.setattr(ia, '_reply_context', forbidden)
    pool = object()
    async def thread(p, owner, peer, *, limit):
        assert p is pool and peer == 77 and limit == 200
        return {'messages': MSGS if owner == 42 else [], 'contact_id': 'fixture'}
    read = AsyncMock(side_effect=thread)
    monkeypatch.setattr(unified_inbox, 'get_thread', read)
    async def personas(p, owner):
        assert p is pool and owner == 42
        return [{'id': 10, 'bot_id': 50}]
    async def faqs(p, pid, *, active_only):
        assert p is pool and pid == 10 and active_only
        return FAQS
    async def products(p, pid, *, active_only):
        assert p is pool and pid == 10 and active_only
        return []
    monkeypatch.setattr(bot_sales_persona, 'list_personas', personas)
    monkeypatch.setattr(bot_sales_persona, 'list_faq', faqs)
    monkeypatch.setattr(bot_sales_persona, 'list_products', products)
    monkeypatch.setattr(bot_sales_persona, 'catalog_currency', lambda p: 'UAH')
    async def owner_tz(p, owner):
        assert p is pool and owner in (42, 43)
        return timezone.utc
    monkeypatch.setattr(crm_promises, 'owner_tz', owner_tz)

    def auth(owner=42, sid='good'):
        return {'Authorization': 'Bearer ' + make_token(owner, SIGNING, sid=sid)}

    async def scenario():
        app = web.Application()
        ia.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            draft_path = '/api/miniapp/inbox/77/ai-draft'
            summary_path = '/api/miniapp/inbox/77/ai-summary'
            for uri in (draft_path, summary_path):
                assert (await client.post(uri)).status == 401
                assert (await client.post(uri, headers=auth(sid='revoked'))).status == 401
            read.assert_not_awaited()
            d = await client.post(draft_path, headers=auth())
            assert d.status == 200
            body = await d.json()
            assert body['draft'] == FAQS[0]['answer'] and body['privacy_blocked']
            assert body['intent']['by'] == 'rules' and body['intent']['intent'] == 'price'
            assert 'persona' not in body and 'state' not in body
            s = await client.post(summary_path, headers=auth())
            assert s.status == 200
            result = await s.json()
            assert result['summary'] and result['privacy_blocked'] and result['intent']['by'] == 'rules'
            assert SECRET in result['summary']
            foreign = await client.post(summary_path, headers=auth(43))
            assert foreign.status == 200
            foreign_body = await foreign.json()
            assert foreign_body['summary'] is None and SECRET not in str(foreign_body)
            read.assert_awaited()
            assert [c.args[1:] for c in read.await_args_list] == [(42, 77), (42, 77), (43, 77)]
            # Errors may contain private material; no exception text in logs or response.
            read.side_effect = RuntimeError(SECRET)
            for uri in (draft_path, summary_path):
                r = await client.post(uri, headers=auth())
                assert r.status == 500 and SECRET not in await r.text()
            assert SECRET not in caplog.text
    asyncio.run(scenario())


# A disposable database validates real owner-scoped joins, not a mocked owner filter.
@pytest.mark.asyncio
async def test_signed_inbox_real_postgres_never_reads_another_owner(migrated_local_dsn, monkeypatch):
    forbidden = _deny_model(monkeypatch)
    monkeypatch.setattr(mini_app_api, '_bot_token', lambda: SIGNING)
    monkeypatch.setattr(owner_sessions, '_REVOKED', set())
    monkeypatch.setattr(ia, '_reply_context', forbidden)
    other_text = 'Сколько стоит платье? SYNTHETIC_OTHER_PRIVATE_RECORD'
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        now = datetime.now(timezone.utc)
        for owner, bot, text, answer in ((42, 911, MSGS[-1]['text'], FAQS[0]['answer']),
                                         (43, 912, other_text, 'Другой приватный ответ')):
            p = await bot_sales_persona.create_persona(pool, owner, 'Синтетический магазин')
            await bot_sales_persona.add_faq(pool, p['id'], owner, FAQS[0]['question'], answer)
            await pool.execute(
                'INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, history, msg_count, last_at) '
                'VALUES($1,77,$2,$3::jsonb,1,$4)', bot, owner,
                json.dumps([{'role': 'user', 'content': text, 'at': now.isoformat()}]), now)
        app = web.Application()
        ia.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            for owner, answer, personal, absent in ((42, FAQS[0]['answer'], SECRET, 'SYNTHETIC_OTHER_PRIVATE_RECORD'),
                                                     (43, 'Другой приватный ответ', 'SYNTHETIC_OTHER_PRIVATE_RECORD', SECRET)):
                headers = {'Authorization': 'Bearer ' + make_token(owner, SIGNING, sid=f'fixture-{owner}')}
                d = await client.post('/api/miniapp/inbox/77/ai-draft', headers=headers)
                assert d.status == 200
                draft = await d.json()
                assert draft['draft'] == answer and draft['privacy_blocked']
                assert draft['intent']['by'] == 'rules' and absent not in str(draft)
                s = await client.post('/api/miniapp/inbox/77/ai-summary', headers=headers)
                assert s.status == 200
                summary = await s.json()
                assert personal in summary['summary'] and absent not in str(summary)
                assert summary['privacy_blocked'] is True and summary['by'] == 'rules'
            assert await pool.fetchval('SELECT COUNT(*) FROM bot_sales_dialogs') == 2
