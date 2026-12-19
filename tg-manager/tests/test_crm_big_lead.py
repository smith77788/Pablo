"""Крупный клиент с первого сообщения: одно сообщение владельцу, без ИИ."""
from __future__ import annotations

import asyncio
import pathlib
import sys
import types

from services import crm_big_lead as B

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_signal():
    for t in ("Нужно 200 штук для офиса", "Работаете оптом?", "Хотим по безналу, с НДС",
              "Нужна партия на 50 кг", "Подарки для сотрудников к Новому году"):
        assert B.signal(t), t
    for t in ("Сколько стоит кружка?", "2 шт можно?", "А доставка есть?", "Мне 5 штук"):
        assert not B.signal(t), t
    assert "&lt;b&gt;" in B.text_for_owner("<b>", "опт")


class _Pool:
    def __init__(self):
        self.claims = set()

    async def fetchval(self, q, owner, bot, chat, quote):
        key = (owner, bot, chat)
        if key in self.claims:
            return None
        self.claims.add(key)
        return 1


def test_notice_once_and_only_early(monkeypatch):
    sent = []
    outbox = types.SimpleNamespace(enqueue=lambda *a: _ok(sent, a))
    quiet = types.SimpleNamespace(should_hold=lambda *a: _no())
    monkeypatch.setitem(sys.modules, "services.notify_outbox", outbox)
    monkeypatch.setitem(sys.modules, "services.quiet_hours", quiet)
    import services
    monkeypatch.setattr(services, "notify_outbox", outbox, raising=False)
    monkeypatch.setattr(services, "quiet_hours", quiet, raising=False)
    monkeypatch.setattr(B, "_markup", lambda: None)
    pool = _Pool()
    run = asyncio.run
    assert run(B.notice(pool, 7, 1, 501, "Анна", "Нужно 100 шт", 0))
    assert not run(B.notice(pool, 7, 1, 501, "Анна", "Нужно 100 шт", 1))   # уже сообщили
    assert not run(B.notice(pool, 7, 1, 502, "Боря", "Нужно 100 шт", 5))   # поздно
    assert not run(B.notice(pool, 7, 1, 503, "Ира", "Сколько стоит?", 0))  # не крупный
    assert len(sent) == 1 and "Похоже, крупный клиент" in sent[0][3]


async def _ok(sent, a):
    sent.append(a)
    return True


async def _no():
    return False


def test_hook_and_no_ai():
    assert "ai_gateway" not in (ROOT / "services/crm_big_lead.py").read_text(encoding="utf-8")
    assert "crm_big_lead.notice(" in (ROOT / "services/bot_sales_persona.py").read_text(encoding="utf-8")
