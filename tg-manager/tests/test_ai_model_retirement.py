"""Снятые модели не ломают ИИ-администратора и не повторяются на каждом такте."""
import asyncio
import sys
import types

import pytest

from services import ai_claude, ai_providers, llm_gate, spintax_ai


@pytest.fixture(autouse=True)
def clean_gate(monkeypatch):
    monkeypatch.setattr(llm_gate, "_STATE", {"pool": None, "cool": {}, "loaded_at": 0.0})
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)


@pytest.mark.parametrize("model", ["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "gemma2-9b-it"])
def test_stale_groq_environment_uses_replacements(monkeypatch, model):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_MODELS", model)
    provider = next(p for p in ai_providers.configured_providers() if p.name == "groq")
    assert model not in provider.models
    assert model not in spintax_ai.models_for(provider)
    assert any(m.startswith("openai/gpt-oss-") for m in provider.models)


@pytest.mark.parametrize("text", ["Error code: 400 model gemma2-9b-it decommissioned",
                                  "The model is no longer available"])
def test_retirement_is_human(text):
    assert spintax_ai.explain_error(RuntimeError(text)) == spintax_ai._GONE


def test_unknown_error_does_not_expose_provider_exception():
    assert "secret" not in spintax_ai.explain_error(RuntimeError("secret raw payload"))


def test_groq_discovers_live_chat_model_and_remembers_rejection(monkeypatch):
    calls = []
    class Completions:
        async def create(self, *, model, **kwargs):
            calls.append(model)
            if model == "retired-model":
                raise RuntimeError("The model retired-model has been decommissioned")
            return types.SimpleNamespace(choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content="готовый пост"), finish_reason="stop")])
    class Models:
        async def list(self):
            return types.SimpleNamespace(data=[types.SimpleNamespace(id=m) for m in
                ["retired-model", "whisper-large-v3", "canopylabs/orpheus-v1", "llama-guard-4", "working-chat"]])
    class Client:
        def __init__(self, **kwargs):
            self.chat = types.SimpleNamespace(completions=Completions())
            self.models = Models()
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=Client))
    provider = ai_providers.AiProvider("groq", "k", "https://example.test", ["retired-model"])
    monkeypatch.setattr(spintax_ai, "configured_providers", lambda: [provider])
    monkeypatch.setattr(spintax_ai, "models_for", lambda p: ["retired-model", "retired-model"])
    assert asyncio.run(spintax_ai.complete("s", "u")) == "готовый пост"
    assert asyncio.run(spintax_ai.complete("s", "u")) == "готовый пост"
    assert calls == ["retired-model", "working-chat", "working-chat"]
    assert asyncio.run(llm_gate.blocked_until("groq", "retired-model")) is None


def test_retirement_is_persisted_and_survives_cache_reload(monkeypatch):
    rows = []
    class Pool:
        async def execute(self, sql, key, until, reason):
            rows.append({"key": key, "until": until, "reason": reason})
        async def fetch(self, sql):
            return rows
    llm_gate.attach(Pool())
    asyncio.run(llm_gate.note_retired("groq", "old"))
    llm_gate._STATE["cool"] = {}
    llm_gate._STATE["loaded_at"] = 0.0
    assert asyncio.run(llm_gate.model_retired("groq", "old"))
    assert not asyncio.run(llm_gate.model_retired("openrouter", "old"))


def _catalog_client(monkeypatch, provider_name, catalog, reply):
    calls = []
    class Completions:
        async def create(self, *, model, **kwargs):
            calls.append(model)
            return reply(model)
    class Models:
        async def list(self):
            return types.SimpleNamespace(data=[types.SimpleNamespace(id=m) for m in catalog])
    class Client:
        def __init__(self, **kwargs):
            self.chat = types.SimpleNamespace(completions=Completions())
            self.models = Models()
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=Client))
    provider = ai_providers.AiProvider(provider_name, "k", "https://example.test", [catalog[0]])
    monkeypatch.setattr(spintax_ai, "configured_providers", lambda: [provider])
    monkeypatch.setattr(spintax_ai, "models_for", lambda p: p.models)
    return calls


@pytest.mark.parametrize("provider_name", ["groq", "openrouter"])
def test_retired_catalog_head_does_not_hide_live_tail(monkeypatch, provider_name):
    suffix = ":free" if provider_name == "openrouter" else ""
    catalog = [m + suffix for m in ("a", "b", "c", "d", "z-live")]
    for model in catalog[:4]:
        asyncio.run(llm_gate.note_retired(provider_name, model, scope=llm_gate.retirement_scope(
            ai_providers.AiProvider(provider_name, "k", "https://example.test", []))))
    def reply(model):
        assert model == catalog[-1]
        return types.SimpleNamespace(choices=[types.SimpleNamespace(
            message=types.SimpleNamespace(content="готовый пост"), finish_reason="stop")])
    calls = _catalog_client(monkeypatch, provider_name, catalog, reply)
    assert asyncio.run(spintax_ai.complete("s", "u")) == "готовый пост"
    assert calls == [catalog[-1]]


@pytest.mark.parametrize("remembered", [False, True])
def test_retired_model_followed_by_live_quota_is_ai_pause(monkeypatch, remembered):
    catalog = ["a-retired", "z-live"]
    class Limited(Exception):
        status_code = 429
    def reply(model):
        if model == catalog[0]:
            raise RuntimeError("model a-retired decommissioned")
        raise Limited("rate limit")
    calls = _catalog_client(monkeypatch, "groq", catalog, reply)
    if remembered:
        asyncio.run(llm_gate.note_retired("groq", catalog[0], scope=llm_gate.retirement_scope(
            ai_providers.AiProvider("groq", "k", "https://example.test", []))))
    for _ in range(2):
        with pytest.raises(spintax_ai.AiPaused):
            asyncio.run(spintax_ai.complete("s", "u"))
    assert calls == (["z-live"] if remembered else catalog)


def test_retirement_scope_changes_with_credentials_and_endpoint():
    provider = ai_providers.AiProvider("groq", "secret-a", "https://one.test", ["old"])
    scope = llm_gate.retirement_scope(provider)
    asyncio.run(llm_gate.note_retired("groq", "old", scope=scope))
    assert asyncio.run(llm_gate.model_retired("groq", "old", scope=scope))
    for changed in [ai_providers.AiProvider("groq", "secret-b", "https://one.test", []),
                    ai_providers.AiProvider("groq", "secret-a", "https://two.test", [])]:
        assert not asyncio.run(llm_gate.model_retired("groq", "old", scope=llm_gate.retirement_scope(changed)))
    assert all("secret" not in key for key in llm_gate._STATE["cool"])
