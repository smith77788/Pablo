"""Контроль качества продаж и память о людях: независимые границы доступа.

27.12.2026 переписку закрыли от внешних моделей, своей модели на сервере нет:
разбор диалогов продавца шёл только по признакам, переигровка правки не
проводилась вовсе, а память брала лишь «меня зовут…» и «я из…». Владелец
28.12 на вопрос о них ответил «Уже должны быть открыты» (решение одной
точкой — ai_gateway.DIALOG_AI_EXTERNAL). Для смешанной переписки QC и
переигровки независимо требуют проверенного локального маршрута.

Диалоги — синтетические, реальных клиентов здесь нет.
"""
from __future__ import annotations

import asyncio
import json

from services import ai_gateway, dialog_rules, sales_qc, sales_replay
from services import semantic_memory as sm

HIST = [
    {"role": "user", "content": "Здравствуйте, нужен диван в гостиную, бюджет до 30 тысяч"},
    {"role": "assistant", "content": "Есть модель «Осло», 28 900, серая ткань."},
    {"role": "user", "content": "А в бежевом есть? У меня кот, ткань нужна антикоготь"},
    {"role": "assistant", "content": "Уточню у менеджера и вернусь с ответом"},
    {"role": "user", "content": "Жаль, тогда посмотрю в другом месте"},
]


def _run(c):
    return asyncio.new_event_loop().run_until_complete(c)


def test_the_owner_decision_opens_quality_control_and_memory():
    assert ai_gateway.DIALOG_AI_EXTERNAL is True and ai_gateway.dialog_ai_allowed() is True


def test_quality_control_asks_only_a_verified_local_model_with_the_dialog(monkeypatch):
    seen = {}

    async def chat(messages, **kw):
        seen.update(kw, prompt=messages[-1]["content"])
        return ai_gateway.AiReply(text=json.dumps({
            "verdict": "lost", "reason": "Бот не знал про бежевую ткань антикоготь, клиент ушёл.",
            "question": "Есть ли диван в бежевой ткани антикоготь?", "answer": ""}, ensure_ascii=False))
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", chat)
    v = _run(sales_qc.review(None, 42, {"history": HIST, "signals": ["заглушка вместо ответа"]}))
    assert seen["local_only"] is True and v["source"] == "local_model"
    assert "антикоготь" in seen["prompt"] and "в другом месте" in seen["prompt"]
    assert v["kind"] == "lost" and "антикоготь" in v["question"]


def test_quality_control_falls_back_to_rules_when_the_model_is_silent(monkeypatch):
    async def chat(messages, **kw):
        return ai_gateway.AiReply(privacy_blocked=True, errors=["local unavailable"])
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", chat)
    v = _run(sales_qc.review(None, 42, {"history": HIST, "signals": ["заглушка вместо ответа"],
                                         "fallback": "Уточню у менеджера и вернусь с ответом"}))
    assert v["kind"] == "wrong" and v["source"] == "rules"


def test_memory_takes_what_rules_cannot_see(monkeypatch):
    """Правила берут только прямо сказанное имя и город; модель — бюджет,
    интерес и боль клиента, без которых продавец переспрашивает."""
    rules = dialog_rules.person_facts([t["content"] for t in HIST if t["role"] == "user"])
    assert "purchases" not in rules and "pain_points" not in rules
    seen, wrote = {}, {}

    async def chat(messages, **kw):
        seen.update(kw, convo=messages[-1]["content"])
        return ai_gateway.AiReply(text=json.dumps({
            "purchases": "диван в гостиную до 30 000", "pain_points": "кот, нужна ткань антикоготь",
            "interests": "бежевый цвет"}, ensure_ascii=False))
    monkeypatch.setattr(ai_gateway, "chat", chat)

    async def upsert(pool, bot_id, user_id, key, value, conf):
        wrote[key] = value
        return True
    monkeypatch.setattr(sm, "_upsert_fact", upsert)

    class Pool:
        async def fetch(self, *_):
            return [{"role": t["role"], "text": t["content"]} for t in reversed(HIST)]
    n = _run(sm.extract_facts_via_gateway(Pool(), 1, 2, 42))
    assert seen["local_only"] is False and "антикоготь" in seen["convo"]
    assert n == 3 and "антикоготь" in wrote["pain_points"]


def test_replay_of_a_fix_runs_with_the_model(monkeypatch):
    from services import bot_sales_persona as bsp
    calls = []

    async def chat(messages, **kw):
        calls.append(kw["local_only"])
        return ai_gateway.AiReply(text="")

    async def persona(*a):
        return {"name": "Fixture", "owner_id": 42, "id": 1}

    async def replay(history, q, *, manager, customer):
        await customer([{"role": "user", "content": "привет"}])
        return None
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", chat)
    monkeypatch.setattr(bsp, "get_persona", persona)
    monkeypatch.setattr(sales_replay, "replay", replay)
    class Pool:
        async def fetchval(self, *_):
            return 2  # owner/persona-scoped proposed candidate
    assert _run(sales_replay.check(Pool(), 42, 1, HIST, 2, "q", "a")) is None
    assert calls == [True], "переигровка допускает только локальную модель"
