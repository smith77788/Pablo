"""Чистые вспомогательные функции каталога и классификации ошибок."""
from __future__ import annotations

import asyncio
import types

import pytest

from services import spintax_ai


@pytest.fixture(autouse=True)
def _reset_retired_models(monkeypatch):
    from services import llm_gate
    monkeypatch.setattr(llm_gate, "_STATE", {"pool": None, "cool": {}, "loaded_at": 0.0})


class _Err(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status_code = status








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






def test_thinking_models_go_last_in_live_catalog():
    class _Models:
        async def list(self):
            return types.SimpleNamespace(data=[types.SimpleNamespace(id=i) for i in (
                "deepseek/deepseek-r1:free", "qwen/qwq-32b:free", "meta-llama/llama-3.3-70b:free")])

    client = types.SimpleNamespace(models=_Models())
    got = asyncio.run(spintax_ai._live_free_models(client))
    assert got[0] == "meta-llama/llama-3.3-70b:free"


def test_failed_and_cut_errors_are_human():
    msg = spintax_ai.summarize_failures([("gone",spintax_ai._GONE),("cut",spintax_ai._CUT)])
    assert "перепробовано моделей: 2" in msg
    assert "модель снята у провайдера" in msg and "оборван" in msg
