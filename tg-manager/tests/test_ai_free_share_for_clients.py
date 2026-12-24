"""Фон не доедает бесплатный ИИ: остаток дня — клиентам, CRM и помощнику.

21.12.2026 ключ Groq был живой, а ИИ во всех модулях молчал: дневной лимит
бесплатного Groq и Gemini к утру съедали фоновые задачи (разогрев чатов,
выжимки, разметка). Владелец попросил бесплатное решение. Проверено:

  • у бесплатных провайдеров есть дневная доля фона, у платных — нет;
  • доля переопределяется в деплое, мусор не ломает её;
  • фон в шлюзе останавливается на исчерпанной доле, помощник и ответ
    клиенту идут как раньше;
  • разогрев чатов не зовёт Groq, когда доля фона исчерпана.
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from services import ai_claude, ai_gateway, ai_providers, llm_gate, llm_share


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class Pool:
    def __init__(self, used=None):
        self.used = dict(used or {})

    async def fetchrow(self, sql, *args):
        return {"calls": self.used[args[0]]} if args[0] in self.used else None

    async def execute(self, sql, *args):
        if "llm_usage" in sql:
            self.used[args[0]] = self.used.get(args[0], 0) + 1
        return "OK"


@pytest.fixture()
def pool(monkeypatch):
    p = Pool()
    monkeypatch.setitem(llm_gate._STATE, "pool", p)
    for name in ("GROQ", "GEMINI", "OPENROUTER", "OPENAI"):
        monkeypatch.delenv(f"LLM_BG_DAILY_{name}", raising=False)
    return p


def test_free_providers_have_a_share_paid_do_not(pool):
    assert llm_share.cap("groq") == 150 and llm_share.cap("openrouter") == 15
    assert llm_share.cap("openai") is None and llm_share.cap("anthropic") is None


def test_the_share_is_set_in_the_deploy(pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_GROQ", "0")
    assert llm_share.cap("groq") == 0
    monkeypatch.setenv("LLM_BG_DAILY_GROQ", "много")
    assert llm_share.cap("groq") == 150


def test_room_ends_when_the_share_is_used(pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_GROQ", "2")
    assert _run(llm_share.room("groq"))
    _run(llm_share.note("groq"))
    _run(llm_share.note("groq"))
    assert pool.used["groq:bg"] == 2
    assert not _run(llm_share.room("groq"))
    assert _run(llm_share.room("openai")), "платный провайдер доли не имеет"


@pytest.fixture()
def gateway(monkeypatch, pool):
    async def none(*a, **k):
        return None

    async def no(*a, **k):
        return False
    for fn in ("blocked_until", "note_ok", "note_limit"):
        monkeypatch.setattr(llm_gate, fn, none)
    monkeypatch.setattr(llm_gate, "model_retired", no)
    monkeypatch.setattr(ai_gateway, "_pool", lambda: None)
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)

    async def no_refresh(**k):
        return []
    monkeypatch.setattr(ai_providers, "refresh_openrouter_models", no_refresh)
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [
        ai_providers.AiProvider("openrouter", "k", "http://x", ["f1:free"]),
        ai_providers.AiProvider("openai", "k", "http://y", ["o1"]),
    ])
    calls = []

    class _C:
        async def create(self, *, model, messages, max_tokens, temperature):
            calls.append(model)
            msg = types.SimpleNamespace(content="ответ " + model)
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=msg, finish_reason="stop")],
                usage=types.SimpleNamespace(prompt_tokens=1, completion_tokens=1))

    class AsyncOpenAI:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=_C())
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=AsyncOpenAI))
    return calls


def test_background_does_not_fall_back_to_paid(gateway, pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_OPENROUTER", "0")
    r = _run(ai_gateway.chat([{"role": "user", "content": "u"}], task=ai_gateway.TASK_BACKGROUND))
    assert gateway == [] and r.privacy_blocked and r.model is None
    assert pool.used == {}


def test_background_privacy_refusal_is_not_counted(gateway, pool):
    r = _run(ai_gateway.chat([{"role": "user", "content": "u"}], task=ai_gateway.TASK_BACKGROUND))
    assert gateway == [] and r.privacy_blocked and pool.used == {}


def test_assistant_privacy_refusal_has_no_provider_or_budget_use(gateway, pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_GROQ", "0")
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [
        ai_providers.AiProvider("groq", "k", "http://x", ["g1"])])
    r = _run(ai_gateway.chat([{"role": "user", "content": "u"}], task=ai_gateway.TASK_ASSISTANT))
    assert gateway == [] and r.privacy_blocked and "groq:bg" not in pool.used


def test_chat_warmup_does_not_call_groq_without_a_share(pool, monkeypatch):
    from services import chat_warmup
    monkeypatch.setenv("LLM_BG_DAILY_GROQ", "0")
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [
        ai_providers.AiProvider("groq", "k", "http://x", ["g1"])])

    class Boom:
        def __init__(self, **kw):
            raise AssertionError("Groq не должен вызываться")
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=Boom))
    text, why = _run(chat_warmup._groq_complete_detailed("s", "u"))
    assert text is None and why == chat_warmup.privacy_reason()
