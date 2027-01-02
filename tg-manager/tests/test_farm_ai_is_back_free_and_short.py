"""Ферма снова пишет посты ИИ сама — бесплатными моделями и до 50 символов.

28.12.2026 автоматический ИИ фермы выключили совсем: на каждом прогоне от 38
до 163 постов стояли без текста. Владелец 29.12: «Можешь вернуть, но ограничь
постов количество в 50 символов». Проверено:

  • запрос фермы доходит до бесплатного провайдера в пределах доли фермы;
  • в платный Claude ферма не ходит никогда, даже с деньгами на счёте;
  • пост ИИ не длиннее 50 символов, обрезка по слову, а промпт просит до 50.
"""
from __future__ import annotations

import asyncio
import random
import sys
import types

from services import ai_claude, ai_gateway, ai_providers, llm_gate, llm_share
from services import resource_farm as rf
from services import resource_farm_ops as ops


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


def _setup(monkeypatch):
    pool = Pool()
    monkeypatch.setitem(llm_gate._STATE, "pool", pool)
    for name in ("GROQ", "ANTHROPIC"):
        monkeypatch.delenv(f"LLM_BG_DAILY_{name}", raising=False)
        monkeypatch.delenv(f"LLM_BG_FARM_DAILY_{name}", raising=False)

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
    calls: list[str] = []

    class _C:
        async def create(self, *, model, **kw):
            calls.append(model)
            msg = types.SimpleNamespace(content="Утро начинается с запаха свежей обжарки зерна")
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=msg, finish_reason="stop")],
                usage=types.SimpleNamespace(prompt_tokens=1, completion_tokens=1))

    class AsyncOpenAI:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=_C())
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=AsyncOpenAI))
    return pool, calls


def test_the_farm_reaches_a_free_model_within_its_share(monkeypatch):
    pool, calls = _setup(monkeypatch)
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)
    txt = _run(ai_gateway.complete("p", system="s", share=llm_share.FARM))
    assert txt and calls == ["g1"]
    assert pool.used["groq:bg"] == 1 and pool.used["groq:bg:farm"] == 1


def test_the_farm_never_pays(monkeypatch):
    pool, calls = _setup(monkeypatch)
    monkeypatch.setenv("LLM_BG_DAILY_ANTHROPIC", "100")
    monkeypatch.setenv("LLM_BG_FARM_DAILY_GROQ", "0")
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)
    paid = []

    async def chat(*a, **k):
        paid.append(1)
        return "платный ответ", {}
    monkeypatch.setattr(ai_claude, "chat", chat)
    assert _run(ai_gateway.complete("p", system="s", share=llm_share.FARM)) is None
    assert calls == [] and paid == []


def test_an_ai_post_is_at_most_50_characters():
    assert rf.FARM_POST_MAX_CHARS == 50
    system, _ = rf.ai_post_prompt({"topic": "кофе"}, "Кофейня", [])
    assert "до 50 символов" in system
    long = "Утро начинается с запаха свежей обжарки зерна и тёплого молока"
    short = rf.fit_ai_post(long)
    assert len(short) <= 50 and long.startswith(short) and not short.endswith(" ")
    assert short.split()[-1] in long.split(), "обрезка по слову, а не посреди слова"
    assert rf.fit_ai_post("  Коротко  и   ясно ") == "Коротко и ясно"


def test_the_farm_publishes_the_short_ai_post(monkeypatch):
    async def fake_complete(prompt, **kw):
        return "Утро начинается с запаха свежей обжарки зерна и тёплого молока"

    class P:
        async def fetch(self, *a):
            return []
    monkeypatch.setattr(ai_gateway, "complete", fake_complete)
    text, src = _run(ops._make_text(P(), 1, {"id": 1, "title": "Кофейня"},
                                    {"ai_share": 100}, random.Random(1)))
    assert src == "ai" and len(text) <= 50 and text.startswith("Утро")


def test_farm_requests_are_spread_over_the_day(monkeypatch):
    """Владелец 29.12.2026: «Растянуть». Сотня запросов за минуты ставила
    бесплатные модели на паузу: из 155 постов текст ИИ получали 6."""
    monkeypatch.delenv("LLM_FARM_MIN_GAP_S", raising=False)
    for name in ("GROQ", "GEMINI", "OPENROUTER"):
        monkeypatch.delenv(f"LLM_BG_FARM_DAILY_{name}", raising=False)
    gap = llm_share.farm_gap_seconds(["groq", "gemini", "openrouter", "openai"])
    assert gap == 86400 / (50 + 30 + 5), "доля фермы делится на сутки; платные не в счёт"
    assert llm_share.farm_gap_seconds([]) == 0.0
    monkeypatch.setenv("LLM_FARM_MIN_GAP_S", "5")
    assert llm_share.farm_gap_seconds(["groq"]) == 5.0
    monkeypatch.delenv("LLM_FARM_MIN_GAP_S")
    llm_share._FARM_PACE["next"] = 0.0
    assert llm_share.farm_pace_refusal(["groq"], now=1000.0) is None
    assert llm_share.farm_pace_refusal(["groq"], now=1001.0) == llm_share.REFUSED_FARM_PACE
    assert llm_share.farm_pace_refusal(["groq"], now=1000.0 + 86400 / 50) is None


def test_an_early_farm_request_waits_without_calling_anyone(monkeypatch):
    pool, calls = _setup(monkeypatch)
    monkeypatch.delenv("LLM_FARM_MIN_GAP_S", raising=False)
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)
    assert _run(ai_gateway.complete("p", system="s", share=llm_share.FARM))
    second = _run(ai_gateway.chat([{"role": "user", "content": "p"}],
                                  task=ai_gateway.TASK_BACKGROUND, share=llm_share.FARM))
    assert calls == ["g1"], "второй запрос фермы ждёт своего шага и наружу не идёт"
    assert not second.ok and second.rationed
    assert pool.used["groq:bg:farm"] == 1
    # CRM и клиенты шагом фермы не держатся.
    assert _run(ai_gateway.complete("p", system="s"))
    assert calls == ["g1", "g1"]


def test_a_failed_farm_request_gives_its_step_back(monkeypatch):
    """Прод 31.12–01.01: шаг (около 9 минут) занимался до лимитов и до модели,
    и запрос, не давший текста, всё равно его съедал. Без текста оставалось
    100–138 постов за прогон. Неудача возвращает шаг; повтор — не раньше пола."""
    monkeypatch.delenv("LLM_FARM_MIN_GAP_S", raising=False)
    llm_share._FARM_PACE["next"] = 0.0
    assert llm_share.farm_pace_refusal(["groq"], now=1000.0) is None
    llm_share.farm_pace_giveback(now=1001.0)
    floor = 1001.0 + llm_share.FARM_PACE_FLOOR_S
    assert llm_share.farm_pace_refusal(["groq"], now=floor - 1) == llm_share.REFUSED_FARM_PACE
    assert llm_share.farm_pace_refusal(["groq"], now=floor) is None
    # Удачный запрос шаг не возвращает: следующий ждёт полного шага.
    assert llm_share.farm_pace_refusal(["groq"], now=floor + 1) == llm_share.REFUSED_FARM_PACE
    # Повторный возврат того же шага ничего не сдвигает.
    llm_share.farm_pace_giveback(now=floor + 2)
    llm_share.farm_pace_giveback(now=floor + 3)
    assert llm_share.farm_pace_refusal(["groq"], now=floor + 4 + llm_share.FARM_PACE_FLOOR_S) is None


def test_gateway_returns_the_step_when_no_model_answers(monkeypatch):
    pool, calls = _setup(monkeypatch)
    monkeypatch.delenv("LLM_FARM_MIN_GAP_S", raising=False)
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)
    llm_share._FARM_PACE["next"] = 0.0
    gave_back = []
    monkeypatch.setattr(llm_share, "farm_pace_giveback", lambda **k: gave_back.append(1))

    async def nobody(*a, **k):
        return False
    monkeypatch.setattr(ai_gateway, "_try_openai_compatible", nobody)
    reply = _run(ai_gateway.chat([{"role": "user", "content": "p"}],
                                 task=ai_gateway.TASK_BACKGROUND, share=llm_share.FARM))
    assert not reply.ok and gave_back == [1]
