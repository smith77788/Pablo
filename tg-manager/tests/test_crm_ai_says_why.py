"""Подсказка CRM: почему «по правилам», и ответ ИИ не теряется (21.12.2026).

Владелец прислал карточку: «ИИ сейчас не ответил — подсказка по правилам» и
«Похоже, договорились: 70» там, где за 70 как раз не получилось.

* Ответ модели с четырьмя фактами и черновиком упирался в max_tokens=450 и
  обрывался посреди JSON; разбор выбрасывал его целиком.
* На любой сбой карточка писала одно и то же: лимит, ключ, квота и ответ не
  по формату были неотличимы.
* Договорённость находилась по слову «Согласен» рядом с ценой из фразы
  «даже если бы и хотел за 70, не получилось бы».
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone

from services import ai_gateway, deal_pacts
from services import crm_next_step as ns

NOW = datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)
TRUNCATED = ('```json\n{"action": "Дружески напомнить о себе позже", "why": "Тепло попрощались, '
             'за 70 не вышло", "message": "Тим, привет! Если ещё актуально \\u2014 напишите", '
             '"remind_days": 14, "brief": ["Обсуждали цену: не 26, а 52", "Пытались найти '
             'вариант за 70, не вышло", "Попрощались тепл')


def test_a_cut_off_answer_keeps_what_arrived_whole():
    s = ns.parse_step(TRUNCATED)
    assert s["action"] == "Дружески напомнить о себе позже"
    assert s["message"] == "Тим, привет! Если ещё актуально — напишите"
    assert s["remind_days"] == 14
    assert s["brief"] == ["Обсуждали цену: не 26, а 52", "Пытались найти вариант за 70, не вышло"]
    assert ns.parse_step('{"why": "без действия", "brief": ["а"') is None


def test_the_answer_has_room_and_is_used(monkeypatch):
    seen = {}

    async def chat(messages, **kw):
        seen.update(kw)
        # Синтетический проверенный локальный маршрут, без внешнего провайдера.
        assert kw.get("local_only") is True
        return ai_gateway.AiReply(text=TRUNCATED, provider="local", providers=["local"])

    async def gather(pool, owner, cid):
        return {"name": "Тим", "crm": {"stage": "proposal"}, "facts": {"ended": True}}

    monkeypatch.setattr(ns, "gather", gather)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", chat)
    monkeypatch.setattr(ns, "_cache", {})
    out = asyncio.run(ns.suggest(None, 7, "c", now=NOW, fresh=True))
    assert out["by"] == "model" and out["action"] == "Дружески напомнить о себе позже"
    assert seen["max_tokens"] >= 800


def _r(**kw):
    return ai_gateway.AiReply(**kw)


def test_the_card_says_why_it_fell_back_to_rules():
    assert ns.ai_note(_r(limited=True, errors=["лимит"])).startswith("Дневной лимит ИИ")
    assert ns.ai_note(_r(text="не JSON", providers=["anthropic"])).startswith("ИИ ответил не по формату")
    assert ns.ai_note(_r()).startswith("ИИ не подключён")
    assert ns.ai_note(_r(providers=["anthropic"], errors=[
        "anthropic/claude: AuthenticationError: Error code: 401 invalid x-api-key"])).startswith(
        "Провайдер ИИ не принял ключ")
    assert ns.ai_note(_r(providers=["openai"], errors=[
        "openai/gpt: RateLimitError: Error code: 429 insufficient_quota"])).startswith(
        "У провайдера ИИ кончилась квота")
    assert ns.ai_note(_r(providers=["openai"], errors=[
        "openai/gpt: на паузе по лимиту"])).startswith("Модели ИИ на паузе")
    assert ns.ai_note(_r(providers=["anthropic"], errors=[
        "anthropic/claude: APITimeoutError: Request timed out"])).startswith("ИИ не успел")
    assert ns.ai_note(None) == "ИИ сейчас не ответил — подсказка по правилам."
    for r in (_r(limited=True), _r(), _r(providers=["x"], errors=["boom"])):
        assert ns.ai_note(r).endswith("— подсказка по правилам.")


def _m(d, t):
    return {"source": "vault", "direction": d, "text": t}


def test_a_failed_attempt_is_not_a_deal():
    msgs = [_m("in", "Будет дешевле?"), _m("out", "Да, будет не 26 а 52)"),
            _m("out", "К сожалению уже не алё( Даже если бы и хотел за 70 не получилось бы"),
            _m("out", "В общем при всём желании, но увы) сейчас прям никак)"),
            _m("in", "Жаль конечно, но ок"), _m("out", "Согласен"),
            _m("in", "Спасибо за обратную связь")]
    assert deal_pacts.detect(msgs, date(2026, 12, 19)) == []


def test_a_real_deal_is_still_found():
    msgs = [_m("out", "3 шт по 50 к пятнице?"), _m("in", "Давайте")]
    found = deal_pacts.detect(msgs, date(2026, 12, 19))
    assert len(found) == 1 and found[0]["qty"] == 3
