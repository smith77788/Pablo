"""Насос очереди уведомлений разносит отправки ОДНОМУ владельцу во времени.

Telegram держит ~1 сообщение в секунду на чат. Насос берёт до 20 строк за проход
и слал их подряд — батч одного владельца снова упирался в лимит (429 → перенос →
затяжка доставки). Теперь между отправками одному и тому же получателю внутри
прохода выдерживается пауза; разные получатели не тормозятся.
"""
from __future__ import annotations

import asyncio

import pytest

from services import notify_outbox as nob


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, uid, text, **k):
        self.sent.append(uid)


class _Pool:
    async def execute(self, *a, **k):
        return "OK"


def _rows(*uids):
    return [{"id": i, "user_id": u, "pref": "op_complete", "text": "t",
             "reply_markup": None, "attempts": 0, "age_s": 0.0}
            for i, u in enumerate(uids, 1)]


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _deliver(monkeypatch, rows):
    """Прогнать deliver_once с мок-очередью; вернуть (порядок отправок, паузы)."""
    bot = _Bot()
    sleeps: list[float] = []

    async def _claim(pool):
        return rows

    async def _drop(pool, rid):
        return None

    async def _fake_sleep(s):
        sleeps.append(float(s))

    monkeypatch.setattr(nob, "_claim", _claim)
    monkeypatch.setattr(nob, "_drop", _drop)
    monkeypatch.setattr(nob.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(nob, "_PER_USER_SEND_GAP_S", 1.1)
    _run(nob.deliver_once(_Pool(), bot))
    return bot.sent, sleeps


def test_same_user_burst_is_spaced(monkeypatch):
    sent, sleeps = _deliver(monkeypatch, _rows(500, 500, 500))
    assert sent == [500, 500, 500], "все три должны уйти"
    # Между тремя отправками одному владельцу — две паузы около gap.
    paced = [s for s in sleeps if s > 0]
    assert len(paced) == 2, f"ожидали 2 паузы между 3 отправками, получили {sleeps}"
    assert all(0 < s <= 1.1 + 0.01 for s in paced)


def test_distinct_users_are_not_spaced(monkeypatch):
    sent, sleeps = _deliver(monkeypatch, _rows(1, 2, 3))
    assert sent == [1, 2, 3]
    assert [s for s in sleeps if s > 0] == [], "разных получателей тормозить не нужно"


def test_first_message_to_a_user_has_no_delay(monkeypatch):
    sent, sleeps = _deliver(monkeypatch, _rows(7))
    assert sent == [7]
    assert [s for s in sleeps if s > 0] == []
