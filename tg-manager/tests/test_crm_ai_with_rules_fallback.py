"""Регрессии ИИ и локального разбора: поведение отдельных путей при отказе.
Sales QC и память частных диалогов используют локальную границу; остальные
тесты здесь проверяют существующее поведение других модулей отдельно.
"""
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
    monkeypatch.setattr(ai_gateway, '_try_claude', never)
    monkeypatch.setattr(ai_gateway, '_try_openai_compatible', never)
    monkeypatch.setattr(ai_gateway, 'check_limit', limits)
    monkeypatch.setattr(ai_gateway, '_record', no_record)
    return calls


def test_inbox_uses_rules_without_provider_attempts(monkeypatch):
    calls = no_providers(monkeypatch)
    messages = [{'direction': 'in', 'text': 'Сколько стоит? ' + SENTINEL}]
    intent = asyncio.run(ia.classify(messages, owner_id=12))
    draft = asyncio.run(ia.draft_reply(messages, owner_id=12, business=SENTINEL))
    summary = asyncio.run(ia.summarize(messages, owner_id=12))
    assert not calls, 'личная переписка ушла модели'
    assert intent['by'] == 'rules' and intent['intent'] == 'price'
    assert draft['by'] == 'rules' and draft['draft'] and SENTINEL not in draft['draft']
    assert summary['by'] == 'rules' and 'Сколько стоит?' in summary['summary']
    assert draft['privacy_blocked'] is True and summary['privacy_blocked'] is True


def test_next_step_stays_private_and_uses_rules(monkeypatch):
    calls = no_providers(monkeypatch)
    # Локальный контур (решение владельца можно вернуть одной точкой).
    monkeypatch.setattr(ai_gateway, 'DIALOG_AI_EXTERNAL', False)
    from services import crm_step_templates
    async def no_template(*a, **k):
        return None
    monkeypatch.setattr(crm_step_templates, 'find', no_template)
    monkeypatch.setattr(ns, '_cache', {})
    ctx = {'name': SENTINEL, 'crm': {'stage': 'contact'}, 'transcript': SENTINEL}
    result = asyncio.run(ns._suggest(None, 12, 'synthetic-contact', ctx, NOW, True))
    assert not calls and result['by'] == 'rules' and 'по правилам' in result['note']
    assert result['privacy_blocked'] is True


def test_next_step_keeps_raw_contact_context_private_when_global_crm_ai_is_enabled(monkeypatch):
    """Общее разрешение CRM не открывает внешним моделям личную переписку."""
    calls = no_providers(monkeypatch)
    from services import crm_step_templates
    async def no_template(*a, **k):
        return None
    monkeypatch.setattr(crm_step_templates, 'find', no_template)
    monkeypatch.setattr(ns, '_cache', {})
    monkeypatch.setattr(ai_gateway, 'DIALOG_AI_EXTERNAL', True)
    monkeypatch.setattr(ai_gateway, 'local_model_available', lambda: False)
    ctx = {'name': SENTINEL, 'crm': {'stage': 'contact'}, 'transcript': 'Кл: Сколько стоит? ' + SENTINEL}
    result = asyncio.run(ns._suggest(None, 12, 'synthetic-contact', ctx, NOW, True))
    assert not calls, 'личная переписка ушла внешней модели'
    assert result['by'] == 'rules' and result['privacy_blocked'] is True
    assert 'Локальная модель' in result['note'] and 'по правилам' in result['note']


def test_promises_keep_private_transcript_local_and_use_rules(monkeypatch):
    calls = no_providers(monkeypatch)
    from zoneinfo import ZoneInfo
    writes = []
    class Pool:
        async def fetchrow(self, query, *a):
            assert a[-1] == 12
            return {'telegram_user_id': 77}
        async def fetchval(self, *a):
            return None
        async def fetch(self, *a):
            return []
        async def execute(self, *a):
            writes.append(a)
    async def messages(*a, **k):
        return [{'direction':'in','text':'Оплачу завтра '+SENTINEL,'_at':NOW,'at':NOW,'role':'user'}]
    async def tz(*a):
        return ZoneInfo('UTC')
    monkeypatch.setattr(cp, '_own_messages', messages)
    monkeypatch.setattr(cp, 'owner_tz', tz)
    async def add(*a, **k):
        assert a[3] == 'client' and k['source'] == 'ai'
        return 1
    monkeypatch.setattr(cp, 'add', add)
    result = asyncio.run(cp.scan_contact(Pool(), 12, '00000000-0000-0000-0000-000000000012', now=NOW, only_new=True))
    assert not calls, 'полная переписка не должна доходить до внешнего провайдера'
    assert result['by'] == 'rules' and result['found'] == 1 and result['added'] == 1
    assert 'Локальный разбор по правилам' in result['note']
    assert any('crm_promise_scans' in w[0] for w in writes), 'разобранное не отмечено'


def test_stored_photo_can_still_be_kept_from_providers(monkeypatch):
    calls = no_providers(monkeypatch)
    reply = asyncio.run(ai_gateway.describe_image(b'fake bytes', hint=SENTINEL, owner_id=12, local_only=True))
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


def test_sales_review_and_memory_stay_local(monkeypatch):
    from services import sales_qc, semantic_memory
    calls = no_providers(monkeypatch)
    # Локальный контур (решение владельца 28.12 можно вернуть одной точкой).
    monkeypatch.setattr(ai_gateway, 'DIALOG_AI_EXTERNAL', False)
    class Pool:
        async def fetch(self, *a):
            return [{'role': 'user', 'text': SENTINEL}]
        async def execute(self, *a):
            raise AssertionError('unprocessed private facts must not be committed')
    assert asyncio.run(sales_qc.review(None, 12, {'signals':['test'], 'history':[{'role':'user','content':SENTINEL}]})) is None
    assert not calls  # private quality review stays local
    assert asyncio.run(semantic_memory.extract_facts_via_gateway(Pool(), 1, 2, 12)) == 0
    assert not calls


def test_voice_judge_keeps_private_context_from_providers(monkeypatch):
    from services import persona_voice
    calls = no_providers(monkeypatch)
    monkeypatch.setattr(ai_gateway, 'DIALOG_AI_EXTERNAL', False)  # закрытый контур
    result, info = asyncio.run(persona_voice.pick_best(['Первый вариант.', 'Второй вариант.'], None, context=SENTINEL, owner_id=12, use_judge=True))
    assert result in {'Первый вариант.', 'Второй вариант.'}
    assert info['by'] == 'rules' and not calls
