"""Регрессия: уведомление об изменении отслеживаемого объекта шло мимо настроек.

services/follow_checker отправлял его напрямую (notify_topics.send): ни выключатель
уведомлений, ни тихие часы его не держали, в ленте мини-аппа его не было, а время
стояло в UTC. Теперь оно идёт через общую дверь db.notify_if_enabled и пишет время
в поясе владельца.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from database import db
from services import follow_checker, owner_time

ROOT = Path(__file__).resolve().parent.parent


def test_follow_change_goes_through_the_notification_door(monkeypatch):
    calls = []

    async def fake_notify(pool, bot, uid, pref, text, reply_markup=None, **kw):
        calls.append((uid, pref, text, kw.get("dedup_key")))
        return True

    async def fake_show(pool, uid, dt, year=True):
        return "24.12.2026 17:05"

    monkeypatch.setattr(db, "notify_if_enabled", fake_notify)
    monkeypatch.setattr(owner_time, "show", fake_show)
    asyncio.run(follow_checker._notify_owner(
        object(), 77, 555, "username_changed", "old", "new", None, None,
        pool=object(), event_id=9))

    assert len(calls) == 1
    uid, pref, text, dedup = calls[0]
    assert (uid, pref, dedup) == (77, "follow_change", "follow:9")
    assert "@new" in text and "17:05" in text
    assert "UTC" not in text


def test_follow_checker_has_no_direct_send():
    src = (ROOT / "services" / "follow_checker.py").read_text(encoding="utf-8")
    assert "notify_topics.send(" not in src
    assert ".send_message(" not in src
