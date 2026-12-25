"""The owner's anti-phishing word and security details never enter group topics."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import notify_topics as T, owner_safeword as sw, notify_outbox, quiet_hours

_REAL_SHOULD_HOLD = quiet_hours.should_hold
from tests.test_notify_topics import OWNER, GROUP, _Pool, _Bot

PRIVATE_TOPIC = "owner_security_dm"
PHRASE = "synthetic-private-word"


class _SecurityPool(_Pool):
    async def fetchval(self, q, *a):
        if "SELECT id FROM owner_sessions" in q:
            return 17
        return await super().fetchval(q, *a)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from database import db
    from services import quiet_hours

    async def settings(*a, **kw):
        return {p: True for p in db.NOTIFY_PREFS}

    monkeypatch.setattr(db, "get_notification_settings", settings)
    monkeypatch.setattr(db, "_feed_record", AsyncMock(return_value=None))
    monkeypatch.setattr(quiet_hours, "should_hold", AsyncMock(return_value=False))
    db._notify_cooldown.clear()
    T.invalidate()
    yield
    db._notify_cooldown.clear()
    T.invalidate()


@pytest.mark.asyncio
@pytest.mark.parametrize("producer", ["drain", "login"])
@pytest.mark.parametrize("phrase", [PHRASE, None])
async def test_actual_security_producer_can_only_notify_owner(monkeypatch, producer, phrase):
    import aiogram
    from services import owner_guard, owner_sessions

    pool, bot = _SecurityPool(mode="group", group=GROUP), _Bot()
    bot.session = SimpleNamespace(close=AsyncMock())
    line = AsyncMock(return_value=sw.alert_suffix(phrase))
    monkeypatch.setattr(sw, "line", line)
    monkeypatch.setattr(aiogram, "Bot", lambda **kw: bot)
    if producer == "drain":
        await owner_guard.alert_drain(pool, OWNER, "export", "fixture-detail")
    else:
        await owner_sessions._alert(pool, OWNER, "fixture-session", "telegram",
                                    {"label": "fixture-device", "ip": "192.0.2.1"}, "device")
    line.assert_awaited_once_with(pool, OWNER)
    bot.session.close.assert_awaited_once()
    assert len(bot.sent) == 1
    chat, text, kwargs = bot.sent[0]
    assert chat == OWNER and "message_thread_id" not in kwargs
    assert bot.created == [] and bot.intros == []
    assert (PHRASE in text) is bool(phrase)


@pytest.mark.asyncio
async def test_retry_marker_survives_and_ordinary_restrictions_still_route(monkeypatch):
    from database import db

    pool = _SecurityPool(mode="group", group=GROUP)
    bot = _Bot(fail_send=[TimeoutError("synthetic failure")])
    queued = AsyncMock(return_value=True)
    monkeypatch.setattr(notify_outbox, "enqueue", queued)
    monkeypatch.setattr(db, "_NOTIFY_RETRY_DELAYS", ())
    text = "fixture security alert" + sw.alert_suffix(PHRASE)
    assert await db.notify_if_enabled(pool, bot, OWNER, "restriction", text, topic=PRIVATE_TOPIC)
    assert bot.created == [] and bot.sent == [] and bot.intros == []
    args, kw = queued.await_args
    assert args[1:4] == (OWNER, "restriction", text)
    assert kw["topic"] == PRIVATE_TOPIC
    # A later dispatcher must stay private despite the group destination.
    await notify_outbox._send(bot, OWNER, text, None, pool=pool, pref="restriction",
                              topic=kw["topic"])
    assert bot.sent[-1][0] == OWNER and not bot.created
    assert "message_thread_id" not in bot.sent[-1][2]
    await T.send(pool, bot, OWNER, "restriction", "обычное ограничение")
    assert bot.sent[-1][0] == GROUP
    assert "message_thread_id" in bot.sent[-1][2]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "old alert" + sw.alert_suffix(PHRASE),
    "🔐 <b>Вход в Infragram с нового устройства</b>\nfixture-device",
    "🌍 <b>Вход в Infragram из новой страны</b>\nfixture-country",
    "🧯 <b>Важное действие в Infragram</b>\nfixture-detail",
    "⚠️ <b>Почта восстановления пароля</b>\nfixture-mail",
])
async def test_legacy_unmarked_security_outbox_routes_only_owner(text):
    pool, bot = _SecurityPool(mode="group", group=GROUP), _Bot()
    await notify_outbox._send(bot, OWNER, text, None, pool=pool, pref="restriction")
    assert bot.sent[-1][0] == OWNER
    assert "message_thread_id" not in bot.sent[-1][2]
    assert bot.created == [] and bot.intros == []


@pytest.mark.asyncio
async def test_explicit_private_marker_overrides_a_precomputed_group_target():
    pool, bot = _SecurityPool(mode="group", group=GROUP), _Bot()
    group_target = T.Target(chat_id=GROUP, thread_id=5, mode="group")
    await T.send(pool, bot, OWNER, "restriction", sw.alert_suffix(PHRASE),
                 topic=PRIVATE_TOPIC, target=group_target)
    assert bot.sent[-1][0] == OWNER and "message_thread_id" not in bot.sent[-1][2]
    assert bot.created == [] and bot.intros == []


@pytest.mark.asyncio
async def test_security_alerts_remain_urgent_without_digest_lookup():
    pool = SimpleNamespace(fetchrow=AsyncMock(side_effect=AssertionError("urgent settings read")))
    # The owner notification preference still controls delivery, but quiet
    # hours must not divert these private security messages into a group digest.
    assert not await _REAL_SHOULD_HOLD(pool, OWNER, "restriction")
    pool.fetchrow.assert_not_awaited()
