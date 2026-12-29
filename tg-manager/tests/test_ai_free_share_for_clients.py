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
    for name in ("GROQ", "GEMINI", "OPENROUTER", "OPENAI", "ANTHROPIC"):
        monkeypatch.delenv(f"LLM_BG_DAILY_{name}", raising=False)
        monkeypatch.delenv(f"LLM_BG_FARM_DAILY_{name}", raising=False)
    return p


def test_free_providers_have_a_share_paid_do_not(pool):
    assert llm_share.cap("groq") == 150 and llm_share.cap("openrouter") == 15
    assert llm_share.cap("openai") is None
    # Claude (27.12.2026): доля фона задаётся в деплое, по умолчанию ноль.
    assert llm_share.cap("anthropic") == 0 and llm_share.cap("anthropic", "farm") == 0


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


def test_background_stops_on_a_used_share_and_goes_to_paid(gateway, pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_OPENROUTER", "0")
    r = _run(ai_gateway.chat([{"role": "user", "content": "u"}], task=ai_gateway.TASK_BACKGROUND))
    assert gateway == ["o1"] and r.model == "o1"
    assert any(llm_share.REFUSED in e for e in r.errors)


def test_background_with_room_is_counted(gateway, pool):
    r = _run(ai_gateway.chat([{"role": "user", "content": "u"}], task=ai_gateway.TASK_BACKGROUND))
    assert r.model == "f1:free" and pool.used.get("openrouter:bg") == 1


def test_the_assistant_is_not_held_by_the_background_share(gateway, pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_GROQ", "0")
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [
        ai_providers.AiProvider("groq", "k", "http://x", ["g1"])])
    r = _run(ai_gateway.chat([{"role": "user", "content": "u"}], task=ai_gateway.TASK_ASSISTANT))
    assert r.model == "g1" and "groq:bg" not in pool.used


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
    assert text is None and why == llm_share.REFUSED


# ── Журнал: штатный отказ по лимитам не заливает прод ─────────────────────────
#
# 21–25.12.2026 ферма каналов на каждом такте спрашивала фоновый ИИ, получала
# «доля исчерпана / на паузе» и писала одну и ту же строку WARNING: от 1,5 до
# 5,3 тысячи в сутки. Настоящие ошибки (например, падение архива правок) в
# журнале тонули.

def _rationed_reply():
    return ai_gateway.AiReply(errors=[
        f"openrouter: {llm_share.REFUSED}",
        "groq/openai/gpt-oss-20b: на паузе по лимиту",
        "anthropic/claude-x: на паузе по лимиту",
    ])


def test_rationed_means_no_provider_was_asked():
    assert _rationed_reply().rationed
    real = ai_gateway.AiReply(errors=["groq/g1: APIConnectionError: boom"])
    assert not real.rationed, "сбой провайдера — не штатный отказ по лимиту"
    mixed = _rationed_reply()
    mixed.errors.append("gemini/g: пустой ответ")
    assert not mixed.rationed
    assert not ai_gateway.AiReply().rationed, "без причин — не отказ по лимиту"
    assert not ai_gateway.AiReply(text="ок", errors=["x: на паузе по лимиту"]).rationed


def test_rationed_refusals_are_logged_once_per_window(monkeypatch, caplog):
    monkeypatch.setattr(ai_gateway, "_RATIONED_LOG", {})
    caplog.set_level("WARNING", logger="services.ai_gateway")
    t0 = 1000.0
    for i in range(50):
        ai_gateway._warn_no_answer("background", _rationed_reply(), now=t0 + i)
    lines = [r for r in caplog.records if "нет ответа" in r.getMessage()]
    assert len(lines) == 1
    later = t0 + ai_gateway.RATIONED_LOG_WINDOW_S + 1
    ai_gateway._warn_no_answer("background", _rationed_reply(), now=later)
    lines = [r.getMessage() for r in caplog.records if "нет ответа" in r.getMessage()]
    assert len(lines) == 2 and "ещё 49 таких же" in lines[1]


def test_real_failures_are_still_logged_every_time(monkeypatch, caplog):
    monkeypatch.setattr(ai_gateway, "_RATIONED_LOG", {})
    caplog.set_level("WARNING", logger="services.ai_gateway")
    for i in range(3):
        ai_gateway._warn_no_answer(
            "background", ai_gateway.AiReply(errors=["groq/g1: APIConnectionError: boom"]), now=float(i))
    assert len([r for r in caplog.records if "нет ответа" in r.getMessage()]) == 3


def test_a_used_share_is_read_once_per_call_not_per_model(gateway, pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_OPENROUTER", "0")
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [
        ai_providers.AiProvider("openrouter", "k", "http://x", [f"m{i}:free" for i in range(30)])])
    reads = []
    real_refusal = llm_share.refusal

    async def counting_refusal(provider, lane=""):
        reads.append(provider)
        return await real_refusal(provider, lane)
    monkeypatch.setattr(llm_share, "refusal", counting_refusal)
    r = _run(ai_gateway.chat([{"role": "user", "content": "u"}], task=ai_gateway.TASK_BACKGROUND))
    assert not r.ok and r.rationed
    assert reads == ["openrouter"], f"доля перечитана {len(reads)} раз"
    assert gateway == []


# ── Своя доля фермы каналов (решение владельца 25.12.2026) ────────────────────
#
# Ферма к утру съедала всю долю фона, и выжимкам CRM ИИ не оставалось. Ферма
# берёт только из своей полосы внутри доли фона; остаток остаётся CRM.

def test_the_farm_lane_is_smaller_than_the_whole_background_share(pool, monkeypatch):
    for prov in ("groq", "gemini", "openrouter"):
        assert 0 < llm_share.cap(prov, llm_share.FARM) < llm_share.cap(prov)
    assert llm_share.cap("openai", llm_share.FARM) is None, "у платного полосы нет"
    monkeypatch.setenv("LLM_BG_FARM_DAILY_GROQ", "7")
    assert llm_share.cap("groq", llm_share.FARM) == 7


def test_a_used_farm_lane_leaves_the_rest_for_crm(pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_FARM_DAILY_GROQ", "2")
    for _ in range(2):
        assert _run(llm_share.room("groq", llm_share.FARM))
        _run(llm_share.note("groq", llm_share.FARM))
    assert pool.used["groq:bg"] == 2 and pool.used["groq:bg:farm"] == 2
    assert not _run(llm_share.room("groq", llm_share.FARM)), "ферма упёрлась в свою полосу"
    assert _run(llm_share.room("groq")), "а остальной фон (CRM) ещё может"
    assert _run(llm_share.refusal("groq", llm_share.FARM)) == llm_share.REFUSED_LANE[llm_share.FARM]


def test_the_farm_also_stops_on_the_whole_background_share(pool, monkeypatch):
    monkeypatch.setenv("LLM_BG_DAILY_GROQ", "1")
    _run(llm_share.note("groq"))
    assert _run(llm_share.refusal("groq", llm_share.FARM)) == llm_share.REFUSED


def test_gateway_farm_uses_its_share_and_keeps_crm(gateway, pool, monkeypatch):
    """Ферма снова ходит к ИИ сама (владелец 29.12.2026), но только в своей доле."""
    monkeypatch.setenv("LLM_BG_FARM_DAILY_OPENROUTER", "1")
    monkeypatch.setenv("LLM_FARM_MIN_GAP_S", "0")  # здесь проверяем долю, а не шаг
    msgs = [{"role": "user", "content": "u"}]
    assert _run(llm_share.refusal("openrouter", llm_share.FARM)) is None
    r = _run(ai_gateway.chat(msgs, task=ai_gateway.TASK_BACKGROUND, share=llm_share.FARM))
    assert r.model == "f1:free" and gateway == ["f1:free"]
    assert pool.used["openrouter:bg:farm"] == 1
    assert _run(llm_share.refusal("openrouter", llm_share.FARM)) == llm_share.REFUSED_LANE[llm_share.FARM]
    assert _run(llm_share.refusal("openai", llm_share.FARM)) == llm_share.REFUSED_FARM_UNMETERED
    r = _run(ai_gateway.chat(msgs, task=ai_gateway.TASK_BACKGROUND, share=llm_share.FARM))
    assert not r.ok and gateway == ["f1:free"], "доля фермы исчерпана, платный OpenAI ферме не положен"
    r = _run(ai_gateway.chat(msgs, task=ai_gateway.TASK_BACKGROUND))
    assert r.model == "f1:free" and gateway == ["f1:free", "f1:free"]


def test_gateway_farm_without_accounting_never_makes_a_provider_call(gateway, monkeypatch):
    monkeypatch.setattr(llm_share, "_pool", lambda: None)
    assert _run(llm_share.refusal("openrouter", llm_share.FARM)) == llm_share.REFUSED_FARM_ACCOUNTING
    result = _run(ai_gateway.chat([{"role": "user", "content": "synthetic"}],
                                 task=ai_gateway.TASK_BACKGROUND, share=llm_share.FARM))
    assert gateway == [] and not result.ok


def test_farm_posts_ask_the_ai_for_one_phrase_through_the_farm_lane(monkeypatch):
    from services import resource_farm as rf
    from services import resource_farm_ops as ops
    system, _ = rf.ai_post_prompt({"topic": "кофе"}, "Кофейня", [])
    assert "одной" in system and str(rf.FARM_POST_MAX_CHARS) in system
    seen = {}

    async def fake_complete(prompt, **kw):
        seen.update(kw)
        return "Утро начинается с запаха свежей обжарки."

    class P:
        async def fetch(self, *a):
            return []
    monkeypatch.setattr(ai_gateway, "complete", fake_complete)
    import random as _r
    text, src = _run(ops._make_text(P(), 1, {"id": 1, "title": "Кофейня"},
                                    {"ai_share": 100}, _r.Random(1)))
    assert src == "ai" and text.startswith("Утро")
    assert seen["share"] == llm_share.FARM
    assert seen["max_tokens"] == rf.FARM_POST_MAX_TOKENS


def test_farm_ai_calls_leave_room_for_a_reasoning_model(monkeypatch):
    """После выкладки 25.12 Groq (gpt-oss-20b, рассуждающая модель) на потолке в
    120 токенов возвращал пустой ответ на каждый пост фермы, а запрос списывался
    с доли фермы. Короткость поста держит промпт, а не потолок токенов."""
    from services import resource_farm as rf
    from services import resource_farm_ops as ops
    assert rf.FARM_POST_MAX_TOKENS >= 400
    seen = {}

    async def fake_complete(prompt, **kw):
        seen.update(kw)
        return "Реплика"
    monkeypatch.setattr(ai_gateway, "complete", fake_complete)
    _run(ops._chat_line(1, "Кофейня", "кофе"))
    assert seen["max_tokens"] >= 400 and seen["share"] == llm_share.FARM
