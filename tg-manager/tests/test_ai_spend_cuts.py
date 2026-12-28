"""Кредитов ИИ хватает на всё: фон не опустошает платный Claude.

23–27.12.2026 счёт Anthropic был пуст. Причина в журнале прода: фоновые
задачи (ферма каналов, выжимки, решения о картинках), исчерпав бесплатные
доли, каждый раз шли в Claude — и пока деньги были, их ели именно они.
Владелец 27.12: «нужно сделать так, чтобы ИИ кредитов хватало на всё,
подрезать всё, что автоматически сжигает токены, добавить бесплатных».
Проверено:

  • фон идёт в Claude только в запас и не больше своей дневной доли;
  • ферма каналов в Claude не ходит вовсе;
  • ответ живому клиенту доля фона не держит;
  • «думающим» бесплатным моделям выключаются рассуждения (иначе пустой ответ);
  • новые бесплатные провайдеры подключаются по ключу;
  • картинки сперва описывают бесплатные модели.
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
    def __init__(self):
        self.used: dict[str, int] = {}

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
    for name in ("GROQ", "GEMINI", "OPENROUTER", "ANTHROPIC", "SAMBANOVA", "CLOUDFLARE"):
        monkeypatch.delenv(f"LLM_BG_DAILY_{name}", raising=False)
        monkeypatch.delenv(f"LLM_BG_FARM_DAILY_{name}", raising=False)
    return p


@pytest.fixture()
def claude(monkeypatch, pool):
    """Claude включён; бесплатный провайдер всегда молчит. → журнал вызовов Claude."""
    async def none(*a, **k):
        return None

    async def no(*a, **k):
        return False
    for fn in ("blocked_until", "note_ok", "note_limit"):
        monkeypatch.setattr(llm_gate, fn, none)
    monkeypatch.setattr(llm_gate, "model_retired", no)
    monkeypatch.setattr(ai_gateway, "_pool", lambda: None)

    async def no_refresh(**k):
        return []
    monkeypatch.setattr(ai_providers, "refresh_openrouter_models", no_refresh)
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [
        ai_providers.AiProvider("groq", "k", "http://x", ["g1"])])

    class _C:
        async def create(self, **kw):
            raise RuntimeError("бесплатный провайдер молчит")

    class AsyncOpenAI:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=_C())
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=AsyncOpenAI))

    calls: list[str] = []
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)

    async def chat(system, history, **kw):
        calls.append("claude")
        return "ответ Claude", {"input_tokens": 3, "output_tokens": 2}
    monkeypatch.setattr(ai_claude, "chat", chat)
    return calls


def _ask(task, share=""):
    return _run(ai_gateway.chat([{"role": "user", "content": "u"}], task=task, share=share))


def test_background_reaches_claude_only_within_its_daily_share(claude, pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_ANTHROPIC", "2")
    assert _ask(ai_gateway.TASK_BACKGROUND).provider == "anthropic"
    assert _ask(ai_gateway.TASK_BACKGROUND).provider == "anthropic"
    third = _ask(ai_gateway.TASK_BACKGROUND)
    assert claude == ["claude", "claude"], "третий фоновый запрос не должен платить"
    assert not third.ok and pool.used["anthropic:bg"] == 2
    assert any(llm_share.REFUSED_PAID in e for e in third.errors)


def test_by_default_background_does_not_pay_at_all(claude, pool):
    """Владелец 27.12.2026: «Я же говорил использовать бесплатные модели»."""
    r = _ask(ai_gateway.TASK_BACKGROUND)
    assert claude == [] and not r.ok
    assert any(llm_share.REFUSED_PAID in e for e in r.errors)


def test_the_channel_farm_never_pays_for_claude(claude, pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_ANTHROPIC", "100")
    r = _ask(ai_gateway.TASK_BACKGROUND, share=llm_share.FARM)
    assert claude == [] and not r.ok
    assert r.privacy_blocked and not r.rationed
    assert _run(llm_share.refusal("anthropic", llm_share.FARM)) == llm_share.REFUSED_FARM_PAID


def test_a_live_customer_is_not_held_by_the_background_share(claude, pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_ANTHROPIC", "0")
    assert _ask(ai_gateway.TASK_CUSTOMER).provider == "anthropic"
    assert _ask(ai_gateway.TASK_ASSISTANT).provider == "anthropic"
    assert "anthropic:bg" not in pool.used


def test_thinking_free_models_are_asked_not_to_think():
    p = ai_providers.extra_params
    assert p("groq", "openai/gpt-oss-20b") == {"reasoning_effort": "low",
                                               "include_reasoning": False}
    assert p("groq", "qwen/qwen3.8-27b") == {"reasoning_effort": "none"}
    assert p("gemini", "gemini-2.5-flash") == {"reasoning_effort": "none"}
    # Чужие поля другие провайдеры отвергают с ошибкой — им ничего не добавляем.
    assert p("openrouter", "openai/gpt-oss-20b:free") == {}
    assert p("gemini", "gemini-2.0-flash") == {}


def test_the_gateway_sends_the_no_thinking_hint(monkeypatch, pool):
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
        ai_providers.AiProvider("groq", "k", "http://x", ["openai/gpt-oss-20b"])])
    seen = {}

    class _C:
        async def create(self, **kw):
            seen.update(kw)
            msg = types.SimpleNamespace(content="пост")
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=msg, finish_reason="stop")],
                usage=types.SimpleNamespace(prompt_tokens=1, completion_tokens=1))

    class AsyncOpenAI:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=_C())
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=AsyncOpenAI))
    r = _ask(ai_gateway.TASK_BACKGROUND)
    assert r.text == "пост"
    assert seen["extra_body"] == {"reasoning_effort": "low", "include_reasoning": False}


def test_new_free_providers_connect_by_key(monkeypatch):
    for name in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY",
                 "OLLAMA_BASE_URL", "AI_PROVIDER_ORDER", "CLOUDFLARE_ACCOUNT_ID",
                 "SAMBANOVA_API_KEY", "CLOUDFLARE_AI_KEY", "CLOUDFLARE_MODELS",
                 "SAMBANOVA_MODELS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ai_providers, "_KEY_OVERRIDES", {})
    assert ai_providers.configured_providers() == []
    ai_providers.set_ai_keys({"SAMBANOVA_API_KEY": "sn-key",
                              "CLOUDFLARE_AI_KEY": "acc123:cf-token"})
    by_name = {p.name: p for p in ai_providers.configured_providers()}
    assert set(by_name) == {"sambanova", "cloudflare"}
    cf = by_name["cloudflare"]
    assert cf.api_key == "cf-token" and "/accounts/acc123/ai/v1" in cf.base_url
    assert by_name["sambanova"].models
    # Новые провайдеры бесплатные: у фона и фермы на них своя доля.
    assert llm_share.cap("cloudflare") and llm_share.cap("sambanova", "farm") is not None


def test_cloudflare_credentials():
    f = ai_providers.cloudflare_credentials
    assert f("acc:tok") == ("acc", "tok")
    assert f("tok", "acc") == ("acc", "tok")
    assert f("tok") == ("", "")
    assert f("", "acc") == ("", "")


def test_both_admin_screens_offer_the_new_keys():
    from services import ai_keys
    ids = [p[0] for p in ai_keys.PROVIDERS]
    assert "sambanova" in ids and "cloudflare" in ids


def test_pictures_are_described_by_free_models_first(monkeypatch, pool):
    async def none(*a, **k):
        return None
    for fn in ("blocked_until", "note_limit"):
        monkeypatch.setattr(llm_gate, fn, none)
    monkeypatch.setattr(ai_gateway, "_pool", lambda: None)
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)

    paid_calls = []

    async def paid(*a, **k):
        paid_calls.append(1)
        return "описание Claude", {"model": "c"}
    monkeypatch.setattr(ai_claude, "describe_image", paid)
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [
        ai_providers.AiProvider("gemini", "k", "http://x", ["gemini-2.0-flash"])])

    class _C:
        async def create(self, **kw):
            msg = types.SimpleNamespace(content="кот на диване")
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)],
                                         usage=None)

    class AsyncOpenAI:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=_C())
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=AsyncOpenAI))
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    r = _run(ai_gateway.describe_image(png))
    assert r.text == "кот на диване" and r.provider == "gemini"
    assert paid_calls == [], "бесплатная модель ответила — Claude не нужен"


def test_the_autonomous_developer_uses_free_models_unless_told(monkeypatch):
    from services import autodev
    used = []

    async def paid(*a, **k):
        used.append("claude")
        return "код", {"input_tokens": 1, "output_tokens": 1}
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)
    monkeypatch.setattr(ai_claude, "complete_with_usage", paid)
    seen = {}

    async def gateway(messages, **kw):
        seen.update(kw)
        return ai_gateway.AiReply(text="план", provider="groq")
    monkeypatch.setattr(ai_gateway, "chat", gateway)
    text, _spent, who = _run(autodev.ask_model("s", "u", 4000))
    assert used == [] and text == "план" and who == "groq"
    assert seen["task"] == ai_gateway.TASK_BACKGROUND
    # Явный выбор владельца по-прежнему работает.
    text, _spent, who = _run(autodev.ask_model("s", "u", 4000, provider="anthropic"))
    assert used == ["claude"] and who == "anthropic"
