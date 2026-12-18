"""Feed-only starts retain the link and never fall back to chat delivery."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from database import db
from services import notify_outbox, quiet_hours


_OWNER = 683281
_PREF = "op_complete"
_LINK = {"fn": "openOpDetail", "arg": 412}
_TITLE = "<b>Операция #412</b> принята исполнителем"


class _SyntheticPool:
    def __init__(self, *, enabled=True):
        self.enabled = enabled
        self.feed = []

    async def fetchrow(self, query, user_id):
        assert "FROM notification_settings" in query
        assert user_id == _OWNER
        return {_PREF: self.enabled}

    async def execute(self, query, *args):
        assert "INSERT INTO notification_feed" in query
        owner, pref, text, dedup, link = args
        self.feed.append((owner, pref, text, dedup, json.loads(link)))


@pytest.fixture
def delivery(monkeypatch):
    monkeypatch.setattr(db, "_notify_cooldown", {})
    should_hold = AsyncMock(return_value=True)
    hold = AsyncMock(return_value=True)
    enqueue = AsyncMock(return_value=True)
    bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=412)),
        edit_message_text=AsyncMock(),
    )
    monkeypatch.setattr(quiet_hours, "should_hold", should_hold)
    monkeypatch.setattr(quiet_hours, "hold", hold)
    monkeypatch.setattr(notify_outbox, "enqueue", enqueue)
    return SimpleNamespace(bot=bot, should_hold=should_hold, hold=hold, enqueue=enqueue)


def _assert_no_chat(delivery):
    delivery.bot.send_message.assert_not_called()
    delivery.bot.edit_message_text.assert_not_called()
    delivery.should_hold.assert_not_called()
    delivery.hold.assert_not_called()
    delivery.enqueue.assert_not_called()


def _feed_only(pool, delivery, **opts):
    return db.notify_if_enabled(
        pool,
        delivery.bot,
        _OWNER,
        _PREF,
        _TITLE,
        dedup_key="start:412",
        link=_LINK,
        miniapp_feed_only=True,
        **opts,
    )


def test_feed_only_keeps_action_and_deduplicates_without_any_chat_delivery(delivery):
    pool = _SyntheticPool()

    async def run():
        assert await _feed_only(pool, delivery, defer_operation_start=True) is True
        assert await _feed_only(pool, delivery) is True

    asyncio.run(run())
    assert pool.feed == [(_OWNER, _PREF, _TITLE, "start:412", _LINK)]
    _assert_no_chat(delivery)


def test_feed_only_honors_notification_preference(delivery):
    pool = _SyntheticPool(enabled=False)
    assert asyncio.run(_feed_only(pool, delivery)) is True
    assert pool.feed == []
    _assert_no_chat(delivery)


def test_feed_only_failure_never_uses_recovery_outbox(monkeypatch, delivery):
    failed = AsyncMock(side_effect=RuntimeError("synthetic feed failure"))
    monkeypatch.setattr(db, "_feed_record", failed)
    assert asyncio.run(_feed_only(_SyntheticPool(), delivery)) is False
    failed.assert_awaited_once()
    assert (_OWNER, _PREF, "start:412") not in db._notify_cooldown
    _assert_no_chat(delivery)


@pytest.mark.parametrize("quiet", [True, False], ids=["quiet-hours", "send"])
def test_feed_only_start_does_not_suppress_terminal_delivery(quiet, delivery):
    pool = _SyntheticPool()
    delivery.should_hold.return_value = quiet
    text = "<b>Операция #412</b> завершена"
    markup = object()

    async def run():
        assert await _feed_only(pool, delivery) is True
        assert await db.notify_if_enabled(
            pool, delivery.bot, _OWNER, _PREF, text, reply_markup=markup,
            dedup_key="done:412", link=_LINK,
        ) is True

    asyncio.run(run())
    assert pool.feed == [
        (_OWNER, _PREF, _TITLE, "start:412", _LINK),
        (_OWNER, _PREF, text, "done:412", _LINK),
    ]
    delivery.should_hold.assert_awaited_once_with(pool, _OWNER, _PREF)
    if quiet:
        delivery.hold.assert_awaited_once_with(pool, _OWNER, _PREF, text)
        delivery.bot.send_message.assert_not_called()
    else:
        delivery.hold.assert_not_called()
        delivery.bot.send_message.assert_awaited_once_with(
            _OWNER, text, parse_mode="HTML", reply_markup=markup,
        )
    delivery.enqueue.assert_not_called()


def test_feed_only_does_not_assume_opt_in_when_settings_read_fails(delivery):
    class Pool(_SyntheticPool):
        unavailable = True

        async def fetchrow(self, query, user_id):
            if self.unavailable:
                raise RuntimeError("synthetic settings read failure")
            return await super().fetchrow(query, user_id)

    async def run():
        opted_out = Pool(enabled=False)
        result = await _feed_only(opted_out, delivery)
        assert not opted_out.feed
        assert result is False
        assert (_OWNER, _PREF, "start:412") not in db._notify_cooldown
        opted_out.unavailable = False
        assert await _feed_only(opted_out, delivery) is True
        assert not opted_out.feed

    asyncio.run(run())
    _assert_no_chat(delivery)


def test_feed_only_can_record_once_after_transient_settings_error(delivery):
    class Pool(_SyntheticPool):
        reads = 0

        async def fetchrow(self, query, user_id):
            self.reads += 1
            if self.reads == 1:
                raise RuntimeError("synthetic settings read failure")
            return await super().fetchrow(query, user_id)

    pool = Pool()

    async def run():
        result = await _feed_only(pool, delivery)
        assert not pool.feed
        assert result is False
        assert await _feed_only(pool, delivery) is True
        assert await _feed_only(pool, delivery) is True

    asyncio.run(run())
    assert pool.reads == 2
    assert pool.feed == [(_OWNER, _PREF, _TITLE, "start:412", _LINK)]
    _assert_no_chat(delivery)


def test_feed_only_keeps_default_when_settings_absence_is_confirmed(delivery):
    class Pool(_SyntheticPool):
        async def fetchrow(self, query, user_id):
            await super().fetchrow(query, user_id)
            return None

    pool = Pool()
    assert asyncio.run(_feed_only(pool, delivery)) is True
    assert pool.feed == [(_OWNER, _PREF, _TITLE, "start:412", _LINK)]
    _assert_no_chat(delivery)


def test_normal_terminal_notice_keeps_existing_settings_failure_fallback(delivery):
    class Pool(_SyntheticPool):
        async def fetchrow(self, query, user_id):
            if "FROM notification_settings" in query:
                raise RuntimeError("synthetic settings read failure")
            return await super().fetchrow(query, user_id)

    pool = Pool()
    delivery.should_hold.return_value = False
    title = "Операция завершена"
    assert asyncio.run(db.notify_if_enabled(
        pool, delivery.bot, _OWNER, _PREF, title, dedup_key="done:412", link=_LINK,
    )) is True
    assert pool.feed == [(_OWNER, _PREF, title, "done:412", _LINK)]
    delivery.bot.send_message.assert_awaited_once_with(
        _OWNER, title, parse_mode="HTML", reply_markup=None,
    )
    delivery.enqueue.assert_not_called()
