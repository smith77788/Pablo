"""Все бесплатные модели OpenRouter в работе, снятые модели не тратят попытки.

Владелец 21.12.2026 поставил свежий ключ OpenRouter и попросил подключить все
бесплатные модели. До этого в работе была одна зашитая модель
(google/gemini-2.0-flash-exp:free), которую OpenRouter давно снял: со свежим
ключом ИИ всё равно не отвечал. Шлюз к тому же брал только первые четыре
модели провайдера ДО проверки пауз — живая пятая не пробовалась вовсе — и не
запоминал снятые модели. Здесь проверено:

  • список бесплатных моделей берётся из каталога OpenRouter, сильные первыми,
    «думающие» последними, картинки и платные — мимо;
  • модели из OPENROUTER_MODELS идут перед каталогом, без каталога — запасная;
  • непрозрачный диалог отклоняется до обнаружения/вызова внешних моделей;
    пауза, снятие и ошибки моделей не меняют эту границу;
  • проверка ИИ не ломает адрес Gemini двойной косой чертой.
"""
from __future__ import annotations

import asyncio
import os
import sys
import types

import pytest

from services import ai_claude, ai_gateway, ai_providers, llm_gate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _prov(name, models):
    return ai_providers.AiProvider(name=name, api_key="k", base_url="http://x", models=models)


CATALOG = [
    {"id": "openai/gpt-4o", "architecture": {"output_modalities": ["text"]}},
    {"id": "deepseek/deepseek-r1:free", "architecture": {"output_modalities": ["text"]}},
    {"id": "some/tiny-model:free", "architecture": {"output_modalities": ["text"]}},
    {"id": "meta-llama/llama-3.3-70b-instruct:free"},
    {"id": "google/gemini-image:free", "architecture": {"output_modalities": ["image"]}},
    {"id": "deepseek/deepseek-chat-v3:free", "architecture": {"output_modalities": ["text"]}},
    "мусор",
]


def test_catalog_gives_every_free_text_model_strong_first():
    got = ai_providers.free_text_models(CATALOG)
    assert got == ["deepseek/deepseek-chat-v3:free", "meta-llama/llama-3.3-70b-instruct:free",
                   "some/tiny-model:free", "deepseek/deepseek-r1:free"]


@pytest.fixture()
def live(monkeypatch):
    monkeypatch.setattr(ai_providers, "_OR_LIVE", {"models": [], "at": 0.0, "tried": 0.0, "key": ""})
    monkeypatch.delenv("OPENROUTER_MODELS", raising=False)
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    return ai_providers._OR_LIVE


def test_without_a_catalog_the_fallback_model_stays(live):
    assert ai_providers.openrouter_models() == [ai_providers._OR_DEFAULT]


def test_catalog_models_are_used_and_explicit_env_goes_first(live, monkeypatch):
    live["models"] = ["a:free", "b:free"]
    assert ai_providers.openrouter_models() == ["a:free", "b:free"]
    monkeypatch.setenv("OPENROUTER_MODEL", "mine/model:free")
    assert ai_providers.openrouter_models() == ["mine/model:free", "a:free", "b:free"]


def test_the_provider_carries_all_free_models(live, monkeypatch):
    monkeypatch.setattr(ai_providers, "_KEY_OVERRIDES", {"OPENROUTER_API_KEY": "sk-or-synthetic"})
    live["models"] = [f"m{i}:free" for i in range(12)]
    prov = next(p for p in ai_providers.configured_providers() if p.name == "openrouter")
    assert prov.models == live["models"]


def test_refresh_without_a_key_does_nothing(live, monkeypatch):
    monkeypatch.setattr(ai_providers, "_KEY_OVERRIDES", {})
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert _run(ai_providers.refresh_openrouter_models()) == []


def test_refresh_is_cached_for_the_same_key(live, monkeypatch):
    import time
    monkeypatch.setattr(ai_providers, "_KEY_OVERRIDES", {"OPENROUTER_API_KEY": "sk-or-synthetic"})
    live.update(models=["x:free"], at=time.monotonic(), key="sk-or-synthetic")
    assert _run(ai_providers.refresh_openrouter_models()) == ["x:free"]


def test_a_gone_model_is_recognised():
    class E(Exception):
        status_code = 404
    assert ai_gateway.model_gone(E("nope"))
    assert ai_gateway.model_gone(RuntimeError("No endpoints found for x:free"))
    assert not ai_gateway.model_gone(RuntimeError("429 rate limit"))


@pytest.fixture()
def gate(monkeypatch):
    state = {"paused": set(), "retired": set(), "noted": []}

    async def blocked(provider, model):
        return 1 if model in state["paused"] else None

    async def retired(provider, model, *, scope=""):
        return model in state["retired"]

    async def note_retired(provider, model, *, scope=""):
        state["noted"].append(model)

    async def none(*a, **k):
        return None
    monkeypatch.setattr(llm_gate, "blocked_until", blocked)
    monkeypatch.setattr(llm_gate, "model_retired", retired)
    monkeypatch.setattr(llm_gate, "note_retired", note_retired)
    for fn in ("note_ok", "note_call", "note_limit"):
        monkeypatch.setattr(llm_gate, fn, none)
    monkeypatch.setattr(ai_gateway, "_pool", lambda: None)
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)

    async def no_refresh(**k):
        return []
    monkeypatch.setattr(ai_providers, "refresh_openrouter_models", no_refresh)
    return state


def _fake_openai(monkeypatch, answers):
    calls = []

    class _C:
        async def create(self, *, model, messages, max_tokens, temperature):
            calls.append(model)
            ans = answers.get(model, RuntimeError("500 server error"))
            if isinstance(ans, Exception):
                raise ans
            msg = types.SimpleNamespace(content=ans)
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=msg, finish_reason="stop")],
                usage=types.SimpleNamespace(prompt_tokens=1, completion_tokens=1))

    class AsyncOpenAI:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=_C())

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=AsyncOpenAI))
    return calls


def _assert_private_chat_refused(gate, monkeypatch, models, answers):
    discovered = []

    def configured():
        discovered.append("configured")
        return [_prov("openrouter", models)]

    async def refresh(**kwargs):
        discovered.append("refresh")
        return []

    monkeypatch.setattr(ai_providers, "configured_providers", configured)
    monkeypatch.setattr(ai_providers, "refresh_openrouter_models", refresh)
    calls = _fake_openai(monkeypatch, answers)
    before = {**gate, "paused": set(gate["paused"]), "retired": set(gate["retired"]),
              "noted": list(gate["noted"])}
    for task in ai_gateway.TASKS:
        for local_only in (True, False):
            reply = _run(ai_gateway.chat([{"role": "user", "content": "synthetic dialogue"}],
                                        task=task, local_only=local_only))
            assert reply.privacy_blocked and not reply.ok and reply.text is None
            assert reply.errors == [ai_gateway.PRIVACY_MESSAGE]
    assert discovered == []
    assert calls == []
    assert gate == before


def test_paused_and_retired_models_cannot_open_private_chat(gate, monkeypatch):
    models = [f"m{i}:free" for i in range(8)]
    gate["paused"].update(models[:3])
    gate["retired"].add(models[3])
    _assert_private_chat_refused(gate, monkeypatch, models, {"m6:free": "Ответ"})


def test_removed_models_cannot_open_private_chat_or_mutate_retirement(gate, monkeypatch):
    models = [f"m{i}:free" for i in range(6)]
    gone = RuntimeError("404 No endpoints found")
    _assert_private_chat_refused(gate, monkeypatch, models,
                                 {"m0:free": gone, "m1:free": gone, "m5:free": "Ок"})


def test_provider_failures_cannot_open_private_chat(gate, monkeypatch):
    models = [f"m{i}:free" for i in range(8)]
    _assert_private_chat_refused(gate, monkeypatch, models, {})


def test_the_check_does_not_double_the_slash_in_the_address():
    src = open(os.path.join(ROOT, "services", "ai_providers.py"), encoding="utf-8").read()
    assert "base_url.rstrip('/')}/chat/completions" in src
    assert '{p.base_url}/chat/completions' not in src
