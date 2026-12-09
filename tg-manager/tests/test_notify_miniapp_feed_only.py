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
