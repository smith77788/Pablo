"""Живая редакция обрабатывает свежие события Telegram ровно один раз."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from services import channel_admin as ca
from services import channel_admin_runner as runner
from services import va_references


class _Transaction:
    async def __aenter__(self):
        return None

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class _Connection:
    def __init__(self):
        self.executed = []

    async def execute(self, query, *args):
        self.executed.append((query, args))

    def transaction(self):
        return _Transaction()


class _Pool:
    def __init__(self, events=None):
        self.events = events or []
        self.fetchvals = [0, 0]
        self.executed = []
        self.conn = _Connection()

    async def fetchval(self, query, *args):
        return self.fetchvals.pop(0)

    async def fetch(self, query, *args):
        if "va_news_inbox" in query:
            return self.events
        return []

    async def fetchrow(self, *args):
        return None

    async def execute(self, query, *args):
        self.executed.append((query, args))

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


def test_signal_hash_is_stable_for_case_and_spacing():
    assert va_references.news_signal_hash(" Новость   Дня! ") == va_references.news_signal_hash(
        "новость дня"
    )
    assert va_references.news_signal_hash("Другое событие") != va_references.news_signal_hash(
        "новость дня"
    )


@pytest.mark.asyncio
async def test_live_events_create_one_review_draft_and_are_consumed(monkeypatch):
    now = datetime.now(UTC)
    events = [{"id": 11, "source_username": "source", "source_message_id": 91,
               "published_at": now, "source_text": "Срочное решение принято"}]
    pool = _Pool(events)
    draft = ca.Draft("Срочные новости", "Текст", [ca._NEWS_REVIEW_REASON], False, False)
    calls = {}

    async def write_post(*args, **kwargs):
        calls["events"] = kwargs["news_events"]
        return draft

    async def save_draft(*args):
        calls["saved"] = True
        return 44

    async def noop(*args, **kwargs):
        return None

    monkeypatch.setattr(ca, "write_post", write_post)
    monkeypatch.setattr(ca, "save_draft", save_draft)
    monkeypatch.setattr(ca, "notify_draft", noop)
    monkeypatch.setattr(ca, "log_event", noop)

    created = await asyncio.wait_for(runner._draft_live_news(
        pool, None, {"owner_id": 7, "channel_id": 8, "posts_per_day": 3},
    ), timeout=2)

    assert created is True
    assert calls == {"events": events, "saved": True}
    update = pool.conn.executed[-1]
    assert "status='drafted'" in update[0]
    assert update[1] == ([11], 44, 7, 8)
    assert any("@source" in reason for reason in draft.reasons)


@pytest.mark.asyncio
async def test_live_event_failure_returns_claim_for_bounded_retry(monkeypatch):
    now = datetime.now(UTC)
    pool = _Pool([{"id": 12, "source_username": "source", "source_message_id": 92,
                   "published_at": now, "source_text": "Сигнал"}])
    monkeypatch.setattr(ca, "write_post", AsyncMock(side_effect=RuntimeError("temporary")))

    assert await runner._draft_live_news(
        pool, None, {"owner_id": 7, "channel_id": 8, "posts_per_day": 3},
    ) is False
    query, args = pool.executed[-1]
    assert "attempts >= 3" in query and "status='drafting'" in query
    assert args == ([12],)


@pytest.mark.asyncio
async def test_scheduled_news_slot_waits_for_event_instead_of_writing_filler(monkeypatch):
    pool = _Pool()
    monkeypatch.setattr(ca, "channel_row", AsyncMock(return_value={"title": "Свежие Новости Украина"}))
    write = AsyncMock()
    monkeypatch.setattr(ca, "write_post", write)
    monkeypatch.setattr(ca, "_has_news_sources", AsyncMock(return_value=True))
    admin = {"owner_id": 7, "channel_id": 8, "publish_mode": "auto", "posts_per_day": 2,
             "window_start": 9, "window_end": 21, "tz_offset": 3, "fail_streak": 0}

    result = await ca.tick_post(pool, None, admin, now=datetime.now(UTC))

    assert result == "news_waiting"
    write.assert_not_awaited()
    assert any("status='skipped'" in query for query, _ in pool.executed)


@pytest.mark.asyncio
async def test_news_channel_writes_intro_before_switching_to_event_mode(monkeypatch):
    pool = _Pool()
    monkeypatch.setattr(ca, "channel_row", AsyncMock(return_value={"title": "Свежие Новости"}))
    write = AsyncMock(return_value=ca.Draft("Знакомство", "Приветствие", [], True, True))
    monkeypatch.setattr(ca, "write_post", write)
    monkeypatch.setattr(ca, "save_draft", AsyncMock(return_value=41))
    monkeypatch.setattr(ca, "notify_draft", AsyncMock())
    monkeypatch.setattr(ca, "log_event", AsyncMock())
    monkeypatch.setattr(ca, "_ok", AsyncMock())
    monkeypatch.setattr(ca, "_next_at", AsyncMock(return_value=datetime.now(UTC)))
    admin = {
        "owner_id": 7, "channel_id": 8, "publish_mode": "review", "posts_per_day": 2,
        "window_start": 9, "window_end": 21, "tz_offset": 3, "fail_streak": 0,
        "intro_pending": True,
    }

    result = await ca.tick_post(pool, None, admin, now=datetime.now(UTC))

    assert result == "draft"
    write.assert_awaited_once()
    assert not any("id=(SELECT id" in query for query, _ in pool.executed)


@pytest.mark.asyncio
async def test_news_scan_processes_bounded_batch_and_enqueues_events(monkeypatch):
    class ScanPool:
        def __init__(self):
            self.query = ""

        async def execute(self, *args):
            return "UPDATE 0"

        async def fetch(self, query, *args):
            self.query = query
            return [
                {"owner_id": 7, "channel_id": 8, "title": "Новости один"},
                {"owner_id": 7, "channel_id": 9, "title": "Новости два"},
            ]

    pool = ScanPool()
    prompts = AsyncMock(return_value=[])
    refresh = AsyncMock(return_value=[])
    drafts = AsyncMock(side_effect=[True, False])
    monkeypatch.setattr(va_references, "for_prompt", prompts)
    monkeypatch.setattr(va_references, "refresh_news_signals", refresh)
    monkeypatch.setattr(runner, "_draft_live_news", drafts)

    result = await runner._scan_live_news(pool, None)

    assert result == {"scanned": 2, "drafts": 1}
    assert "LIKE ANY" in pool.query and f"LIMIT {runner._NEWS_CANDIDATES}" in pool.query
    assert refresh.await_count == 2
    assert all(call.kwargs == {"force": True, "enqueue_events": True}
               for call in refresh.await_args_list)


@pytest.mark.asyncio
async def test_next_news_waits_while_the_last_post_is_still_queued(monkeypatch):
    """Один сюжет из двух источников за минуты: пока первый пост в очереди
    публикации, антидубль его не видит (он смотрит на вышедшие). Раньше второй
    источник проходил проверки, и новость выходила дважды."""
    now = datetime.now(UTC)
    pool = _Pool([{"id": 13, "source_username": "other", "source_message_id": 93,
                   "published_at": now, "source_text": "Та же новость"}])
    pool.fetchvals = [0, 1]  # черновиков нет; прошлый пост ещё в очереди
    write = AsyncMock(side_effect=RuntimeError("не должен вызываться"))
    monkeypatch.setattr(ca, "write_post", write)
    assert await runner._draft_live_news(
        pool, None, {"owner_id": 7, "channel_id": 8, "posts_per_day": 3,
                     "publish_mode": "auto", "last_op_id": 501},
    ) is False
    assert not write.called, "новость пишется, пока прошлый пост ещё не вышел"
    assert not pool.executed, "сигнал занят, хотя канал ждёт прошлую публикацию"


@pytest.mark.asyncio
async def test_autonomous_news_post_is_tracked_like_a_scheduled_one(monkeypatch):
    now = datetime.now(UTC)
    pool = _Pool([{"id": 14, "source_username": "src", "source_message_id": 94,
                   "published_at": now, "source_text": "Новость"}])
    draft = ca.Draft("Срочные новости", "Текст новости достаточной длины", [], False, True)
    tracked = {}

    async def noop(*a, **k):
        return None

    async def after(pool_, owner_id, channel_id, op_id, is_intro):
        tracked.update(owner=owner_id, channel=channel_id, op=op_id)

    monkeypatch.setattr(ca, "write_post", AsyncMock(return_value=draft))
    monkeypatch.setattr(ca, "is_duplicate_of_recent", AsyncMock(return_value=False))
    monkeypatch.setattr(ca, "publish", AsyncMock(return_value=777))
    monkeypatch.setattr(ca, "_after_publish", after)
    monkeypatch.setattr(ca, "log_event", noop)
    assert await runner._draft_live_news(
        pool, None, {"owner_id": 7, "channel_id": 8, "posts_per_day": 3,
                     "publish_mode": "auto"},
    ) is True
    assert tracked == {"owner": 7, "channel": 8, "op": 777}, (
        "автономная новость не отмечена как последняя публикация канала")
