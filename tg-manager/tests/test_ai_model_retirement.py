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








def test_retirement_scope_changes_with_credentials_and_endpoint():
    provider = ai_providers.AiProvider("groq", "secret-a", "https://one.test", ["old"])
    scope = llm_gate.retirement_scope(provider)
    asyncio.run(llm_gate.note_retired("groq", "old", scope=scope))
    assert asyncio.run(llm_gate.model_retired("groq", "old", scope=scope))
    for changed in [ai_providers.AiProvider("groq", "secret-b", "https://one.test", []),
                    ai_providers.AiProvider("groq", "secret-a", "https://two.test", [])]:
        assert not asyncio.run(llm_gate.model_retired("groq", "old", scope=llm_gate.retirement_scope(changed)))
    assert all("secret" not in key for key in llm_gate._STATE["cool"])


@pytest.mark.parametrize("provider_name",["groq","openrouter"])
def test_retired_catalog_head_does_not_hide_live_tail(provider_name):
    suffix = ":free" if provider_name == "openrouter" else ""
    catalog = [m + suffix for m in ("a","b","c","d","z-live")]
    for model in catalog[:4]:
        asyncio.run(llm_gate.note_retired(provider_name,model))
    assert asyncio.run(spintax_ai._eligible_models(catalog,provider_name,(),4)) == [catalog[-1]]
