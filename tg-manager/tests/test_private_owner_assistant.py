"""Owner assistant cannot export private prompts, memory or attached files."""
from types import SimpleNamespace as NS
import asyncio
import sys

from bot.handlers import ai_assistant as aa

PRIVATE = 'SYNTHETIC_PRIVATE_OWNER_1430'


def test_direct_provider_never_receives_private_prompt_or_memory(monkeypatch):
    calls = []
    provider = NS(name='synthetic', model='fake', api_key='synthetic', base_url='https://fixture.invalid')
    monkeypatch.setattr(aa, 'configured_providers', lambda: [provider], raising=False)
    from services import ai_gateway, ai_memory, llm_gate
    async def allowed(*a, **k): return True, {}
    async def zero(*a, **k): return None
    async def search(*a, **k):
        calls.append(('memory', a))
        return []
    async def create(**kw):
        calls.append(('provider', kw))
        return NS(usage=None, choices=[NS(finish_reason='stop', message=NS(content='fake answer'))])
    monkeypatch.setattr(ai_gateway, 'check_limit', allowed)
    monkeypatch.setattr(ai_gateway, 'order_candidates', lambda *a: [(provider, 'fake')])
    monkeypatch.setattr(ai_gateway, 'record_usage', zero)
    monkeypatch.setattr(llm_gate, 'blocked_until', zero)
    monkeypatch.setattr(llm_gate, 'note_ok', zero)
    monkeypatch.setattr(ai_memory, 'search', search)
    monkeypatch.setitem(sys.modules, 'openai', NS(AsyncOpenAI=lambda **k: NS(chat=NS(completions=NS(create=create)))))
    out = asyncio.run(aa._call_ai_providers([{'role':'user','content':PRIVATE}], None, 12))
    assert not calls
    assert out == {'__privacy_blocked__':True}


class FakeState:
    def __init__(self):
        self.data = {'messages':[{'role':'user','content':'previous'}], 'turns':1}
        self.writes = []
    async def get_data(self): return self.data
    async def update_data(self, **kw): self.writes.append(kw)


class FakeMessage:
    def __init__(self):
        self.from_user = NS(id=12)
        self.chat = NS(id=4)
        self.chat_actions = []
        async def typing(*a, **k): self.chat_actions.append((a, k))
        self.bot = NS(send_chat_action=typing)
        self.sent = []
    async def answer(self, text, **kw):
        self.sent.append(text)
        return self
    async def edit_text(self, text, **kw): self.sent.append(text)


def test_refusal_does_not_pollute_history_or_memory(monkeypatch):
    async def no_action(*a, **k): return None
    async def blocked(*a, **k): return {'__privacy_blocked__':True}
    async def forbidden(*a, **k): raise AssertionError('refusal must not be parsed as model memory')
    async def display(_thinking, msg, text, **kw): msg.sent.append(text)
    monkeypatch.setattr(aa, '_fast_parse_action', no_action)
    monkeypatch.setattr(aa, '_call_ai_providers', blocked)
    monkeypatch.setattr(aa, '_parse_and_save_memory', forbidden)
    monkeypatch.setattr(aa, '_edit_or_answer_long', display)
    state, msg = FakeState(), FakeMessage()
    asyncio.run(aa._process_ai_turn(msg,state,None,None,PRIVATE))
    assert state.data['messages'] == [{'role':'user','content':'previous'}] and not state.writes
    assert 'Локальная модель недоступна' in msg.sent[-1]
    assert PRIVATE not in msg.sent[-1]
    assert msg.chat_actions == [((4, 'typing'), {})]


def test_private_document_does_not_download_or_enter_prompt(monkeypatch):
    calls = []
    async def forbidden(*a, **k):
        calls.append(True)
        raise ValueError('synthetic')
    monkeypatch.setattr(aa, '_read_attached_document', forbidden)
    state, msg = FakeState(), FakeMessage()
    asyncio.run(aa.msg_ai_document(msg,state,None,None))
    assert not calls and not state.writes
    assert 'Локальная модель недоступна' in msg.sent[-1]


def test_retry_refuses_without_replaying_old_answer_or_mutating_state(monkeypatch):
    calls = []
    acknowledged = []
    async def acknowledge(*a, **k): acknowledged.append((a, k))
    async def blocked(*a, **k): return {'__privacy_blocked__':True}
    async def display(_thinking, msg, text, **kw):
        calls.append(text)
    monkeypatch.setattr(aa, 'safe_answer', acknowledge)
    monkeypatch.setattr(aa, '_call_ai_providers', blocked)
    monkeypatch.setattr(aa, '_edit_or_answer_long', display)
    state, msg = FakeState(), FakeMessage()
    callback = NS(message=msg, from_user=NS(id=12))
    asyncio.run(aa.cb_ai_retry(callback,state,None,None))
    assert not state.writes and state.data['messages'] == [{'role':'user','content':'previous'}]
    assert acknowledged == [((callback,), {})]
    assert calls and 'Локальная модель недоступна' in calls[-1] and '__privacy_blocked__' not in calls[-1]
