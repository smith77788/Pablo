"""Перебор ИИ-моделей переживает снятые бесплатные модели OpenRouter.

Виртуальный администратор падал с «ни один AI-провайдер не ответил: 404 No
endpoints found for mistralai/mistral-7b-instruct:free»: все зашитые бесплатные
модели OpenRouter были сняты, а сообщение показывало только последнюю ошибку.
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from services import ai_claude, spintax_ai
from services.ai_providers import AiProvider
from services.spintax_service import SpintaxServiceError


@pytest.fixture(autouse=True)
def _reset_retired_models(monkeypatch):
    from services import llm_gate
    monkeypatch.setattr(llm_gate, "_STATE", {"pool": None, "cool": {}, "loaded_at": 0.0})


class _Err(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status_code = status


def _fake_openai(monkeypatch, *, live, catalog, calls, cut=()):
    class _Completions:
        async def create(self, *, model, **kw):
            calls.append(model)
            if model in cut:
                msg = types.SimpleNamespace(content="Але давайте подивимось на реальність")
                return types.SimpleNamespace(choices=[types.SimpleNamespace(
                    message=msg, finish_reason="length")])
            if model in live:
                msg = types.SimpleNamespace(content="готовый пост")
                return types.SimpleNamespace(choices=[types.SimpleNamespace(
                    message=msg, finish_reason="stop")])
            raise _Err(404, f"Error code: 404 - No endpoints found for {model}.")

    class _Models:
        async def list(self):
            return types.SimpleNamespace(data=[types.SimpleNamespace(id=i) for i in catalog])

    class AsyncOpenAI:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=_Completions())
            self.models = _Models()

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=AsyncOpenAI))
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)
    monkeypatch.setenv("SPIN_MODELS", "dead/a:free")
    prov = AiProvider(name="openrouter", api_key="k", base_url="https://x",
                      models=["dead/b:free", "mistralai/mistral-7b-instruct:free"])
    monkeypatch.setattr(spintax_ai, "configured_providers", lambda: [prov])


def test_dead_models_fall_through_to_live_catalog(monkeypatch):
    calls: list = []
    _fake_openai(monkeypatch, live={"qwen/qwen3:free"},
                 catalog=["openai/gpt-4o", "qwen/qwen3:free", "dead/b:free"], calls=calls)
    assert asyncio.run(spintax_ai.complete("s", "u")) == "готовый пост"
    assert calls[-1] == "qwen/qwen3:free"
    assert calls.count("dead/b:free") == 1, "снятую модель пробовали повторно"
    assert "openai/gpt-4o" not in calls, "платную модель взяли без спроса"


def test_all_failed_message_is_human(monkeypatch):
    calls: list = []
    _fake_openai(monkeypatch, live=set(), catalog=[], calls=calls)
    with pytest.raises(SpintaxServiceError) as e:
        asyncio.run(spintax_ai.complete("s", "u"))
    msg = str(e.value)
    assert "перепробовано моделей: 3" in msg and "модель снята у провайдера" in msg
    assert "No endpoints" not in msg


@pytest.mark.parametrize("status,text,needle", [
    (401, "bad", "ключ не принят"), (402, "x", "нет средств"),
    (429, "x", "лимит"), (503, "x", "сбой на стороне"),
])
def test_explain_error(status, text, needle):
    assert needle in spintax_ai.explain_error(_Err(status, text))


def test_dead_mistral_not_in_defaults(monkeypatch):
    from services import ai_providers
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.delenv("OPENROUTER_MODELS", raising=False)
    prov = [p for p in ai_providers.configured_providers() if p.name == "openrouter"][0]
    assert "mistralai/mistral-7b-instruct:free" not in prov.models


def test_cut_answer_is_not_returned_next_model_is_tried(monkeypatch):
    """Пост в канале обрывался на полуслове: ответ, упёршийся в лимит, принимался."""
    calls: list = []
    _fake_openai(monkeypatch, live={"dead/b:free"}, catalog=[], calls=calls, cut={"dead/a:free"})
    assert asyncio.run(spintax_ai.complete("s", "u")) == "готовый пост"
    assert calls[:2] == ["dead/a:free", "dead/b:free"]


def test_only_cut_answers_give_human_error(monkeypatch):
    calls: list = []
    _fake_openai(monkeypatch, live=set(), catalog=[], calls=calls,
                 cut={"dead/a:free", "dead/b:free", "mistralai/mistral-7b-instruct:free"})
    with pytest.raises(SpintaxServiceError) as e:
        asyncio.run(spintax_ai.complete("s", "u"))
    assert "оборван" in str(e.value)


def test_thinking_models_go_last_in_live_catalog():
    class _Models:
        async def list(self):
            return types.SimpleNamespace(data=[types.SimpleNamespace(id=i) for i in (
                "deepseek/deepseek-r1:free", "qwen/qwq-32b:free", "meta-llama/llama-3.3-70b:free")])

    client = types.SimpleNamespace(models=_Models())
    got = asyncio.run(spintax_ai._live_free_models(client))
    assert got[0] == "meta-llama/llama-3.3-70b:free"


def _cost_probe(monkeypatch, providers, *, outcomes=None, catalog=()):
    """Observe construction/catalog/completion separately; no real SDK or credentials."""
    constructors = []
    calls = []
    catalogs = []
    outcomes = outcomes or {}

    class Completions:
        def __init__(self, base):
            self.base = base

        async def create(self, *, model, **kwargs):
            calls.append((self.base, model))
            result = outcomes.get(model, "synthetic result")
            if isinstance(result, Exception):
                raise result
            return types.SimpleNamespace(choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content=result), finish_reason="stop")])

    class Models:
        def __init__(self, base):
            self.base = base

        async def list(self):
            catalogs.append(self.base)
            return types.SimpleNamespace(data=[types.SimpleNamespace(id=m) for m in catalog])

    class AsyncOpenAI:
        def __init__(self, *, base_url, **kwargs):
            constructors.append(base_url)
            self.chat = types.SimpleNamespace(completions=Completions(base_url))
            self.models = Models(base_url)

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=AsyncOpenAI))
    monkeypatch.setattr(spintax_ai, "configured_providers", lambda: providers)
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)

    async def no_claude(*args, **kwargs):
        pytest.fail("automated path reached Claude")

    monkeypatch.setattr(ai_claude, "complete", no_claude)
    return constructors, calls, catalogs


_OR = "https://openrouter.ai/api/v1"


def _cost_provider(name="openrouter", base=_OR, models=("fixture/model:free",)):
    return AiProvider(name=name, api_key="synthetic", base_url=base, models=list(models))


@pytest.mark.parametrize("provider", [
    _cost_provider("openai", "https://api.openai.com/v1"),
    _cost_provider("groq", "https://api.groq.com/openai/v1"),
    _cost_provider("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/"),
    _cost_provider("sambanova", "https://api.sambanova.ai/v1"),
    _cost_provider("cloudflare", "https://api.cloudflare.com/client/v4/accounts/fixture/ai/v1"),
    _cost_provider("ollama", "http://127.0.0.1:1234/v1"),
    _cost_provider("unknown", _OR),
    _cost_provider(base="https://fixture.invalid/v1"),
    _cost_provider(base="https://openrouter.ai.fixture.invalid/api/v1"),
    _cost_provider(base="https://openrouter.ai/api/v1?custom=1"),
    _cost_provider(base="http://openrouter.ai/api/v1"),
    _cost_provider(base="https://fixture.invalid@openrouter.ai/api/v1"),
    _cost_provider(base=_OR + "//"),
])
def test_automatic_cost_admission_rejects_unverified_provider_before_sdk(monkeypatch, provider):
    monkeypatch.setenv("SPIN_MODELS", "fixture/model:free")
    constructors, calls, catalogs = _cost_probe(monkeypatch, [provider])
    with pytest.raises(SpintaxServiceError) as exc:
        asyncio.run(spintax_ai.complete("synthetic s", "synthetic u", paid_fallback=False))
    assert not isinstance(exc.value, spintax_ai.AiPaused)
    assert ":free" in str(exc.value) and "запрос не отправлен" in str(exc.value)
    assert "synthetic" not in str(exc.value) and "https://" not in str(exc.value)
    assert constructors == calls == catalogs == []


def test_automatic_cost_admission_does_not_construct_sdk_for_only_paid_overrides(monkeypatch):
    monkeypatch.setenv("SPIN_MODELS", "fixture/paid,fixture/free:FREE,fixture/free:free-extra")
    constructors, calls, catalogs = _cost_probe(
        monkeypatch, [_cost_provider(models=("fixture/another-paid",))])
    with pytest.raises(SpintaxServiceError) as exc:
        asyncio.run(spintax_ai.complete("synthetic s", "synthetic u", paid_fallback=False))
    assert not isinstance(exc.value, spintax_ai.AiPaused)
    assert ":free" in str(exc.value) and "запрос не отправлен" in str(exc.value)
    assert "synthetic" not in str(exc.value) and "https://" not in str(exc.value)
    assert constructors == calls == catalogs == []


def test_automatic_cost_admission_no_provider_is_unavailable_not_quota(monkeypatch):
    constructors, calls, catalogs = _cost_probe(monkeypatch, [])
    with pytest.raises(SpintaxServiceError) as exc:
        asyncio.run(spintax_ai.complete("synthetic s", "synthetic u", paid_fallback=False))
    assert not isinstance(exc.value, spintax_ai.AiPaused)
    assert ":free" in str(exc.value) and "запрос не отправлен" in str(exc.value)
    assert "synthetic" not in str(exc.value) and "https://" not in str(exc.value)
    assert constructors == calls == catalogs == []


@pytest.mark.parametrize("base", [_OR, _OR + "/"])
def test_automatic_cost_admission_filters_overrides_preserving_free_order(monkeypatch, base):
    monkeypatch.setenv("SPIN_MODELS", "fixture/paid,fixture/free-override:free")
    providers = [_cost_provider("openai", "https://api.openai.com/v1"),
                 _cost_provider(base=base, models=("fixture/configured-paid", "fixture/configured:free"))]
    constructors, calls, catalogs = _cost_probe(
        monkeypatch, providers,
        outcomes={"fixture/free-override:free": _Err(503, "fixture failure")})
    assert asyncio.run(spintax_ai.complete(
        "synthetic s", "synthetic u", paid_fallback=False)) == "synthetic result"
    assert constructors == [base]
    assert calls == [(base, "fixture/free-override:free"), (base, "fixture/configured:free")]
    assert catalogs == []


def test_automatic_cost_admission_live_catalog_cannot_admit_paid_model(monkeypatch):
    monkeypatch.setenv("SPIN_MODELS", "fixture/retired:free")
    constructors, calls, catalogs = _cost_probe(
        monkeypatch, [_cost_provider(models=())],
        outcomes={"fixture/retired:free": _Err(404, "No endpoints found")},
        catalog=("fixture/paid", "fixture/retired:free", "fixture/live:free"))
    assert asyncio.run(spintax_ai.complete(
        "synthetic s", "synthetic u", paid_fallback=False)) == "synthetic result"
    assert constructors == [_OR] and catalogs == [_OR]
    assert calls == [(_OR, "fixture/retired:free"), (_OR, "fixture/live:free")]


def test_automatic_cost_admission_rechecks_discovered_candidates(monkeypatch):
    monkeypatch.setenv("SPIN_MODELS", "fixture/retired:free")
    constructors, calls, catalogs = _cost_probe(
        monkeypatch, [_cost_provider(models=())],
        outcomes={"fixture/retired:free": _Err(404, "No endpoints found")})

    async def malformed_catalog(*args, **kwargs):
        return ["fixture/paid", "fixture/allowed:free"]

    monkeypatch.setattr(spintax_ai, "_live_models", malformed_catalog)
    assert asyncio.run(spintax_ai.complete(
        "synthetic s", "synthetic u", paid_fallback=False)) == "synthetic result"
    assert constructors == [_OR] and catalogs == []
    assert calls == [(_OR, "fixture/retired:free"), (_OR, "fixture/allowed:free")]


def test_automatic_cost_admission_preserves_actual_quota_wait(monkeypatch):
    monkeypatch.setenv("SPIN_MODELS", "fixture/limited:free")
    constructors, calls, catalogs = _cost_probe(
        monkeypatch, [_cost_provider(models=("fixture/paid",)),
                      _cost_provider("openai", "https://api.openai.com/v1")],
        outcomes={"fixture/limited:free": _Err(429, "rate limit")})
    with pytest.raises(spintax_ai.AiPaused) as exc:
        asyncio.run(spintax_ai.complete("synthetic s", "synthetic u", paid_fallback=False))
    assert exc.value.retry_at is not None
    assert constructors == [_OR] and catalogs == []
    assert calls == [(_OR, "fixture/limited:free")]


def test_manual_cost_admission_existing_provider_and_model_choice_unchanged(monkeypatch):
    custom = "https://fixture.invalid/v1"
    monkeypatch.setenv("SPIN_MODELS", "fixture/paid")
    constructors, calls, catalogs = _cost_probe(
        monkeypatch, [_cost_provider(base=custom, models=("fixture/configured",))])
    assert asyncio.run(spintax_ai.complete("synthetic s", "synthetic u")) == "synthetic result"
    assert constructors == [custom] and catalogs == []
    assert calls == [(custom, "fixture/paid")]



def test_manual_claude_fallback_unchanged(monkeypatch):
    constructors, calls, catalogs = _cost_probe(monkeypatch, [])
    claude_calls = []

    async def manual_claude(*args):
        claude_calls.append(args)
        return "synthetic manual result"

    monkeypatch.setattr(ai_claude, "complete", manual_claude)
    assert asyncio.run(spintax_ai.complete("synthetic s", "synthetic u")) == "synthetic manual result"
    assert constructors == calls == catalogs == []
    assert claude_calls == [("synthetic s", "synthetic u")]
