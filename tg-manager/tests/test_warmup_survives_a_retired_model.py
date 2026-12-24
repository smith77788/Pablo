"""Legacy model failure conditions must not cause an external private request."""
from __future__ import annotations

import asyncio

import pytest

from services import chat_warmup as cw


@pytest.fixture(autouse=True)
def _reset_retired_models(monkeypatch):
    from services import llm_gate
    monkeypatch.setattr(llm_gate, "_STATE", {"pool": None, "cool": {}, "loaded_at": 0.0})


class _Model:
    def __init__(self, mid):
        self.id = mid


class _Listing:
    def __init__(self, ids):
        self.data = [_Model(i) for i in ids]


class _Msg:
    def __init__(self, content):
        self.message = type("M", (), {"content": content})()


class _Resp:
    def __init__(self, content):
        self.choices = [_Msg(content)]


class _Models:
    def __init__(self, ids, boom=False):
        self._ids, self._boom = ids, boom

    async def list(self):
        if self._boom:
            raise RuntimeError("список недоступен")
        return _Listing(self._ids)


class _Completions:
    def __init__(self, dead: str, error: Exception):
        self.dead, self.error, self.asked = dead, error, []

    async def create(self, *, model, messages, **kw):
        self.asked.append(model)
        if model == self.dead:
            raise self.error
        return _Resp("норм тема, го")


class _Client:
    def __init__(self, dead, error, ids, boom=False):
        self.chat = type("C", (), {})()
        self.chat.completions = _Completions(dead, error)
        self.models = _Models(ids, boom)


def _patch(monkeypatch, client):
    import services.ai_providers as ap

    prov = type("P", (), {"name": "groq", "api_key": "k", "base_url": "u"})()
    monkeypatch.setattr(ap, "configured_providers", lambda: [prov])
    import openai
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: client)


# ── Распознавание отказа ─────────────────────────────────────────────────────


@pytest.mark.parametrize("text", [
    "The model `llama-3.3-70b-versatile` has been decommissioned",
    "model_not_found: no such model",
    "This model does not exist",
    "model is no longer available",
])
def test_a_retired_model_is_recognised(text):
    assert cw._is_model_error(RuntimeError(text)), text


@pytest.mark.parametrize("text", [
    "Invalid API key provided",
    "Rate limit reached for requests",
    "Connection reset by peer",
    "insufficient_quota: you exceeded your current quota",
])
def test_other_failures_are_not_model_failures(text):
    assert not cw._is_model_error(RuntimeError(text)), (
        f"«{text}» принято за снятую модель — будет лишний запрос списка "
        f"моделей и второй вызов на каждом ходу"
    )


@pytest.mark.parametrize("error,ids,boom", [
    ("model retired", ["working-chat"], False),
    ("model not found", ["whisper-large", "working-chat"], False),
    ("invalid API key", ["working-chat"], False),
    ("model decommissioned", [], True),
    ("rate limit", ["working-chat"], False),
    ("connection reset", [], False),
])
def test_no_external_generation_or_fallback_even_if_model_is_configured(monkeypatch, error, ids, boom):
    dead = cw.GROQ_WARMUP_MODEL
    client = _Client(dead, RuntimeError(error), ids, boom)
    _patch(monkeypatch, client)
    for _ in range(2):
        text, reason = asyncio.run(cw._groq_complete_detailed("s", "u"))
        assert text is None and reason == cw.privacy_reason()
    assert client.chat.completions.asked == []
