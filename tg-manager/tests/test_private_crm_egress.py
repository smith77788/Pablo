"""Private CRM/inbox inputs never reach normal or fallback provider."""
from __future__ import annotations
import asyncio
from datetime import datetime, timezone

from services import ai_gateway, ai_inbox_assist as ia, crm_next_step as ns, crm_promises as cp

SENTINEL = 'SYNTHETIC_PRIVATE_CONTACT_1330'
NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)


def no_providers(monkeypatch):
    calls = []
    async def never(*a, **kw):
        calls.append(a)
        return False
    async def limits(*a, **kw):
        return True, {}
    async def no_record(*a, **kw):
        return None
    from services import ai_claude, ai_providers
    def no_discovery(*args, **kwargs):
        calls.append(args)
        return []
    def no_client(*args, **kwargs):
        calls.append(args)
        raise AssertionError("SDK construction not permitted")
    monkeypatch.setattr(ai_providers, 'configured_providers', no_discovery)
    monkeypatch.setattr(ai_providers, 'refresh_openrouter_models', never)
    monkeypatch.setattr(ai_claude, 'enabled', no_discovery)
    monkeypatch.setattr(ai_claude, '_make_client', no_client)
    monkeypatch.setattr(ai_gateway, 'check_limit', limits)
    monkeypatch.setattr(ai_gateway, '_record', no_record)
    return calls


def test_inbox_private_transcript_uses_rules_and_honest_unavailable(monkeypatch):
    calls = no_providers(monkeypatch)
    messages = [{'direction': 'in', 'text': 'Сколько стоит? ' + SENTINEL}]
    intent = asyncio.run(ia.classify(messages, owner_id=12))
    draft = asyncio.run(ia.draft_reply(messages, owner_id=12, business=SENTINEL))
    summary = asyncio.run(ia.summarize(messages, owner_id=12))
    assert not calls
    assert intent['by'] == 'rules' and intent['intent'] == 'price'
    assert draft['draft'] is None and 'локальн' in draft['reason'].lower()
    assert summary['summary'] is None and 'локальн' in summary['reason'].lower()


def test_next_step_private_contact_never_leaves_gateway(monkeypatch):
    calls = no_providers(monkeypatch)
    from services import crm_step_templates
    async def no_template(*a, **k):
        return None
    monkeypatch.setattr(crm_step_templates, 'find', no_template)
    monkeypatch.setattr(ns, '_cache', {})
    ctx = {'name': SENTINEL, 'crm': {'stage': 'contact'}, 'transcript': SENTINEL}
    result = asyncio.run(ns._suggest(None, 12, 'synthetic-contact', ctx, NOW, True))
    assert not calls and result['by'] == 'rules' and 'локальн' in result['note'].lower()


def test_promises_private_scan_does_not_advance_receipt_when_local_unavailable(monkeypatch):
    calls = no_providers(monkeypatch)
    from zoneinfo import ZoneInfo
    writes = []
    class Pool:
        async def fetchrow(self, query, *a):
            assert a[-1] == 12
            return {'telegram_user_id': 77}
        async def fetchval(self, *a):
            return None
        async def execute(self, *a):
            writes.append(a)
    async def messages(*a, **k):
        return [{'direction':'in','text':'Оплачу завтра '+SENTINEL,'_at':NOW,'at':NOW,'role':'user'}]
    async def tz(*a):
        return ZoneInfo('UTC')
    monkeypatch.setattr(cp, '_own_messages', messages)
    monkeypatch.setattr(cp, 'owner_tz', tz)
    result = asyncio.run(cp.scan_contact(Pool(), 12, '00000000-0000-0000-0000-000000000012', now=NOW, only_new=True))
    assert not calls and not writes
    assert result['by'] == 'none' and 'локальн' in result['note'].lower()


def test_private_image_and_legacy_memory_cannot_use_provider_or_credentials(monkeypatch):
    calls = no_providers(monkeypatch)
    from services import semantic_memory
    class NoExternalProvider:
        def __getattr__(self, name):
            raise AssertionError('legacy provider access: ' + name)
    class NoWrite:
        async def execute(self, *args):
            raise AssertionError('must not persist unprocessed memory')
    assert asyncio.run(semantic_memory.extract_facts(NoWrite(), 1, 2, SENTINEL, NoExternalProvider())) == {}
    reply = asyncio.run(ai_gateway.describe_image(b'private fake bytes', hint=SENTINEL, owner_id=12, local_only=True))
    assert reply.privacy_blocked and not reply.text and not calls


def test_background_promises_do_not_mark_privacy_blocked_as_processed(monkeypatch):
    writes = []
    class Pool:
        async def fetch(self, *a):
            return [{'owner_id': 12, 'contact_id': '00000000-0000-0000-0000-000000000012', 'last_at': NOW}]
        async def execute(self, *a):
            writes.append(a)
    async def deferred(*a, **kw):
        return {'by':'none','privacy_blocked':True,'note':'Локальная модель недоступна'}
    monkeypatch.setattr(cp, 'scan_contact', deferred)
    assert asyncio.run(cp.scan_recent(Pool())) == 0 and not writes


def test_sales_review_and_memory_do_not_export_history(monkeypatch):
    from services import sales_qc, semantic_memory
    calls = no_providers(monkeypatch)
    class Pool:
        async def fetch(self, *a):
            return [{'role': 'user', 'text': SENTINEL}]
        async def execute(self, *a):
            raise AssertionError('unprocessed private facts must not be committed')
    assert asyncio.run(sales_qc.review(None, 12, {'signals':['test'], 'history':[{'role':'user','content':SENTINEL}]})) is None
    assert asyncio.run(semantic_memory.extract_facts_via_gateway(Pool(), 1, 2, 12)) == 0
    assert not calls


def test_private_voice_judge_cannot_call_external_model(monkeypatch):
    from services import persona_voice
    calls = no_providers(monkeypatch)
    result, info = asyncio.run(persona_voice.pick_best(['Первый вариант.', 'Второй вариант.'], None, context=SENTINEL, owner_id=12, use_judge=True))
    assert result in {'Первый вариант.', 'Второй вариант.'}
    assert info['by'] == 'rules' and not calls
