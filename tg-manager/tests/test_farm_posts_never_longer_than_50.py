"""Ферма отлёжки не публикует ничего длиннее 50 символов — ни одним путём.

29.12.2026 владелец: «ограничь постов количество в 50 символов». PR 1355 обрезал
только пост ИИ. 01.01.2027 владелец: «Ферма отлёжки до сих пор публикует длинные
посты и не учитывает ограничение в 50 символов». Причина: остальные пути шли мимо
обрезки —

  • заготовка профиля уходила целиком (`spin(body)[:3900]`), в том числе каждый раз,
    когда ИИ не ответил или выпала доля заготовок (по умолчанию половина постов);
  • реплика участника в группе — до 200 символов, промпт просил до 120;
  • черновик лаборатории одобрялся до 4096 символов, а проверка ещё и советовала
    писать длиннее 80.

Здесь каждый путь проверен поведением: что именно уходит в Telegram.
"""
from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta, timezone

import pytest

from services import ai_gateway
from services import resource_farm as rf
from services import resource_farm_ops as ops
from services.resource_lifecycle import drafts, staging

LONG_TEMPLATE = ("{Доброе|Хорошее} утро! Сегодня разбираем, как выбрать первый телескоп, "
                 "не переплатить за лишнее и не бросить астрономию через неделю после покупки.")
LONG_AI = "Утро начинается с запаха свежей обжарки зерна и тёплого молока в большой кружке"
LIMIT = 50


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _Pool:
    """Минимальный пул: журнал постов пустой, слот всегда свободен."""

    def __init__(self):
        self.sql: list[tuple[str, tuple]] = []

    async def fetch(self, sql, *args):
        return []

    async def fetchval(self, sql, *args):
        self.sql.append((sql, args))
        return 1 if "INSERT INTO farm_post_log" in sql else None

    async def execute(self, sql, *args):
        self.sql.append((sql, args))
        return "OK"


def _no_ai(monkeypatch, reply=None):
    async def complete(prompt, **kw):
        return reply
    monkeypatch.setattr(ai_gateway, "complete", complete)


def test_the_limit_is_the_owners_50():
    assert rf.FARM_POST_MAX_CHARS == LIMIT
    assert staging.TEXT_LIMIT == LIMIT


@pytest.mark.parametrize("seed", range(20))
def test_a_template_post_is_cut_to_50_by_word(monkeypatch, seed):
    _no_ai(monkeypatch)
    text, src = _run(ops._make_text(_Pool(), 1, {"id": 1, "title": "Телескопы"},
                                    {"ai_share": 0, "templates": [LONG_TEMPLATE]}, random.Random(seed)))
    assert src == "template" and 0 < len(text) <= LIMIT
    assert text.split()[-1].strip(",.!") in LONG_TEMPLATE, "обрезка по слову, а не посреди слова"
    assert "{" not in text and "|" not in text


def test_when_ai_is_silent_the_template_fallback_is_short_too(monkeypatch):
    _no_ai(monkeypatch, None)
    text, src = _run(ops._make_text(_Pool(), 1, {"id": 1, "title": "Телескопы"},
                                    {"ai_share": 100, "templates": [LONG_TEMPLATE]}, random.Random(3)))
    assert src == "template" and len(text) <= LIMIT


def test_a_long_ai_answer_is_short(monkeypatch):
    _no_ai(monkeypatch, LONG_AI)
    text, src = _run(ops._make_text(_Pool(), 1, {"id": 1, "title": "Кофейня"},
                                    {"ai_share": 100}, random.Random(1)))
    assert src == "ai" and len(text) <= LIMIT


def test_a_short_template_keeps_its_markup_and_lines():
    short = "<b>Доброе утро</b>\nКофе уже готов"
    assert rf.fit_post(short) == short, "короткий пост не трогаем"
    tagged = "<b>" + LONG_TEMPLATE.replace("{Доброе|Хорошее}", "Доброе") + "</b> &amp; ещё"
    assert len(rf.fit_post(tagged)) <= LIMIT and "<b>" not in rf.fit_post(tagged)
    assert len(rf.fit_post("х" * 80)) == LIMIT, "одно длинное слово режется по лимиту"


def test_the_live_post_sends_at_most_50(monkeypatch):
    """Живой пост: в Telegram уходит не длиннее 50 символов."""
    _no_ai(monkeypatch)
    sent: list[str] = []

    async def post_to_channel(session, tg_id, text, **kw):
        sent.append(text)
        return {"msg_id": 7}

    async def no_draft(*a, **k):
        return None
    from services import account_manager as am
    monkeypatch.setattr(am, "post_to_channel", post_to_channel)
    monkeypatch.setattr(ops.drafts, "claim", no_draft)
    res = {"id": 1, "title": "Телескопы", "tg_id": 100, "access_hash": 5, "username": "",
           "next_post_at": datetime.now(timezone.utc), "created_at": datetime.now(timezone.utc) - timedelta(days=3)}
    out = _run(ops._post_one(_Pool(), 1, {"session_str": "s"}, res,
                             {"ai_share": 0, "templates": [LONG_TEMPLATE]}, random.Random(5)))
    assert out == "ok" and sent and all(len(t) <= LIMIT for t in sent)


def test_a_group_reply_is_at_most_50(monkeypatch):
    prompts: list[str] = []

    async def complete(prompt, **kw):
        prompts.append(prompt)
        return "«" + LONG_AI + "»"
    monkeypatch.setattr(ai_gateway, "complete", complete)
    line = _run(ops._chat_line(1, "Кофейня", "кофе"))
    assert 0 < len(line) <= LIMIT and "до 50 символов" in prompts[0]


def test_a_lab_draft_longer_than_50_cannot_be_approved():
    values = {"purpose": "publish", "topic": "космос", "language": "ru"}
    ok = staging.review("Телескоп начинается с бинокля и терпения", values, {}, [])
    assert ok["can_approve"] and ok["limit"] == LIMIT
    assert "short" not in {i["code"] for i in ok["issues"]}, "проверка больше не просит писать длиннее"
    long = staging.review("Телескоп начинается с бинокля, терпения и ясного неба над дачей", values, {}, [])
    assert not long["can_approve"] and "long" in {i["code"] for i in long["issues"] if i["blocking"]}
    # Разметка не съедает лимит: считаются видимые символы.
    assert staging.review("<b>Телескоп начинается с бинокля</b>", values, {}, [])["can_approve"]


def test_a_long_draft_approved_before_the_limit_is_not_published(monkeypatch):
    """Черновик, одобренный до лимита, не уходит целиком и не режется молча: возвращается на правку."""
    values = {"purpose": "publish", "topic": "космос", "language": "ru"}
    body = "Телескоп начинается с бинокля, терпения и ясного неба над дачей"
    short = "Телескоп начинается с бинокля"
    rows = [{"id": 1, "approval_hash": staging.approval_hash(body, values), "body": body},
            {"id": 2, "approval_hash": staging.approval_hash(short, values), "body": short}]
    done: list[tuple] = []

    class _Tx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _Conn(_Tx):
        def transaction(self):
            return _Tx()

        async def fetch(self, sql, *args):
            return rows

        async def execute(self, sql, *args):
            done.append((sql, args))

    class _P:
        async def execute(self, *a):
            return "OK"

        async def fetchval(self, *a):
            return 1

        def acquire(self):
            return _Conn()

    async def _values(*a):
        return values
    monkeypatch.setattr(drafts, "_values", _values)
    got = _run(drafts.claim(_P(), 1, 10, datetime.now(timezone.utc)))
    assert got == {"id": 2, "text": short}
    back = [a for s, a in done if "status='draft'" in s]
    assert back and back[0][0] == 1 and "50" in back[0][1]
