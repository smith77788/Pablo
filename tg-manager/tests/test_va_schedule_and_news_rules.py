"""Виртуальный администратор: дыры, найденные аудитом 24.12.2026 (чистая логика).

Каждый тест описывает поведение, которое владелец видел в канале: пропавшие дни,
посты ночью, мебельный магазин, ставший новостной редакцией.
"""
from __future__ import annotations

import random
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import channel_admin as ca
from services import channel_admin_runner as runner

UTC = timezone.utc
MSK = timedelta(hours=3)


@pytest.mark.parametrize("per_day", [1, 2, 3, 4, 6, 12])
@pytest.mark.parametrize("peaks", [None, [10, 14, 19]])
def test_every_day_gets_exactly_the_requested_number_of_slots(per_day, peaks):
    """«1 пост в день» давал то два слота в день, то один, а предел их срезал."""
    rng = random.Random(per_day)
    at = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    days: Counter = Counter()
    prev = at
    for _ in range(per_day * 40):
        at = ca.next_slot(at, posts_per_day=per_day, window_start=9, window_end=21,
                          tz_offset=3, rng=rng, peak_hours=peaks)
        assert at > prev and 9 <= (at + MSK).hour < 21
        prev = at
        days[(at + MSK).date()] += 1
    assert set(days.values()) == {per_day} and len(days) == 40


def test_one_post_a_day_explores_the_whole_window():
    at, hours = datetime(2026, 12, 1, tzinfo=UTC), set()
    rng = random.Random(3)
    for _ in range(60):
        at = ca.next_slot(at, posts_per_day=1, window_start=9, window_end=21, tz_offset=3, rng=rng)
        hours.add((at + MSK).hour)
    assert min(hours) < 12 and max(hours) >= 17


def test_daily_cap_counts_the_channels_calendar_day():
    now = datetime(2026, 12, 2, 7, 0, tzinfo=UTC)  # 10:00 по Москве
    start = ca.local_day_start({"tz_offset": 3}, now)
    assert start == datetime(2026, 12, 1, 21, 0, tzinfo=UTC)
    assert datetime(2026, 12, 1, 16, 0, tzinfo=UTC) < start, "вчерашний вечерний пост съел сегодняшний"


ADMIN = {"window_start": 9, "window_end": 21, "tz_offset": 3}


@pytest.mark.parametrize("hour_msk,expected", [
    (12, (1, 12)), (21, (2, 9)), (23, (2, 9)), (3, (1, 9)),
])
def test_into_window_moves_night_to_the_morning(hour_msk, expected):
    at = datetime(2026, 12, 1, hour_msk, 0, tzinfo=UTC) - MSK
    got = ca.into_window(at, ADMIN) + MSK
    assert (got.day, got.hour) == expected


def test_into_window_grace_covers_a_window_that_ends_at_midnight():
    admin = {"window_start": 10, "window_end": 24, "tz_offset": 0}
    at = datetime(2026, 12, 2, 0, 5, tzinfo=UTC)
    assert ca.into_window(at, admin, grace=timedelta(minutes=30)) == at
    assert ca.into_window(at, admin).hour == 10


@pytest.mark.asyncio
async def test_retry_after_an_evening_failure_does_not_post_at_night(monkeypatch):
    pool = SimpleNamespace(execute=AsyncMock())
    monkeypatch.setattr(ca, "log_event", AsyncMock())
    now = datetime.now(UTC)
    # Окно, которое закончилось час назад: любой повтор «через час» — уже ночь.
    ended = (now - timedelta(hours=1)).hour
    admin = {"owner_id": 1, "channel_id": 2, "tz_offset": 0,
             "window_start": max(0, ended - 1), "window_end": max(1, ended)}
    await ca._fail(pool, None, admin, "сбой", retry_in=timedelta(hours=1))
    at = pool.execute.await_args.args[5]
    assert at > now and ca.into_window(at, admin) == at


@pytest.mark.asyncio
async def test_waiting_for_ai_limit_does_not_post_at_night(monkeypatch):
    pool = SimpleNamespace(execute=AsyncMock())
    monkeypatch.setattr(ca, "log_event", AsyncMock())
    now = datetime(2026, 12, 1, 17, 55, tzinfo=UTC)  # 20:55 по Москве
    await ca._wait_ai(pool, {**ADMIN, "owner_id": 1, "channel_id": 2}, now + timedelta(minutes=40), now)
    at = pool.execute.await_args.args[3] + MSK
    assert (at.day, at.hour) == (2, 9)


@pytest.mark.parametrize("title", [
    "Новостройки Москвы", "Новинки мебели от фабрики", "Информационная безопасность для бизнеса",
    "Новости компании Ромашка",
])
def test_business_channels_are_not_newsrooms(title):
    assert ca.is_news_channel({"title": title}) is False


@pytest.mark.parametrize("title", [
    "Новости Казахстана", "Свежие Новости Украина", "Новини Києва", "Crypto News",
    "Сводка происшествий", "Информационное агентство Юг",
])
def test_real_newsrooms_are_still_recognised(title):
    assert ca.is_news_channel({"title": title}) is True


def test_news_word_deep_in_a_business_topic_does_not_make_a_newsroom():
    assert not ca.is_news_channel({
        "title": "Ремонт квартир", "topic": "Советы по ремонту, подбор материалов, новости отрасли",
        "brief": {"niche": "ремонт", "offer": "новостная рассылка"}})
    assert ca.is_news_channel({"title": "Город 24", "topic": "Оперативные новости Самары"})


def test_only_ukrainian_newsrooms_get_the_ukrainian_pillar():
    kz = [n for n, _ in ca.news_pillars({"title": "Новости Казахстана"})]
    ua = [n for n, _ in ca.news_pillars({"title": "Новини України"})]
    assert not any("Украин" in n for n in kz) and "Главное за день" in kz
    assert "Главное по Украине" in ua


def test_owner_edited_news_pillars_are_kept_and_legacy_ones_replaced():
    wanted = [n for n, _ in ca.news_pillars({"title": "Новости Казахстана"})]
    legacy = [n for n, _ in ca._NEWS_PILLARS]
    assert ca._keeps_news_pillars(["Новости спорта", "Афиша"], wanted)
    assert not ca._keeps_news_pillars(legacy, wanted)
    assert ca._keeps_news_pillars(legacy, legacy)
    assert not ca._keeps_news_pillars(["Полезные советы"], wanted)


RU = "Новые правила вступают в силу с понедельника, жителям советуют заранее проверить документы и сроки"
UK = "Нові правила набирають чинності з понеділка, мешканцям радять завчасно перевірити документи й терміни"
EN = "New rules come into force on Monday and residents are advised to check their documents in advance"


def test_wrong_language_is_caught_by_the_editor():
    assert ca.wrong_language(UK, "ru") and ca.wrong_language(RU, "uk") and ca.wrong_language(RU, "en")
    assert ca.wrong_language(EN, "ru")
    for text, lang in ((RU, "ru"), (UK, "uk"), (EN, "en"), (UK, ""), ("Привет", "en")):
        assert not ca.wrong_language(text, lang)
    assert not ca.wrong_language(RU + " https://example.com/very/long/latin/path/to/the/page @manager_name", "ru")


@pytest.mark.asyncio
async def test_language_mismatch_is_a_review_reason(monkeypatch):
    from services import editorial_review
    monkeypatch.setattr(editorial_review, "review_draft",
                        AsyncMock(return_value=SimpleNamespace(reasons=[])))
    ctx = {"profile": {"lang": "ru"}, "recent": [], "rival_names": []}
    assert await ca.review_text(None, 1, 2, ctx, UK + ".") == ["пост не на русском языке"]
    assert await ca.review_text(None, 1, 2, ctx, RU + ".") == []


@pytest.mark.parametrize("extra,quiet", [
    ({}, True), ({"last_error": "Жду ИИ: лимит"}, True),
    ({"last_error": "нет прав"}, False), ({"pending_drafts": 2}, False),
])
def test_report_does_not_say_all_is_well_when_it_is_not(extra, quiet):
    out = ca.format_daily_report([("Канал", {"posts_7d": 1, **extra})])
    assert ("Вмешательство не требуется" in out) is quiet
    assert ("Нужно ваше внимание" in out) is not quiet


@pytest.mark.asyncio
async def test_ai_limit_does_not_burn_a_news_attempt(monkeypatch):
    executed = []

    class _Pool:
        async def fetchval(self, q, *a):
            return 0

        async def fetch(self, q, *a):
            return [{"id": 5, "source_username": "s", "source_message_id": 1,
                     "published_at": datetime.now(UTC), "source_text": "x"}]

        async def execute(self, q, *a):
            executed.append((q, a))

    monkeypatch.setattr(ca, "write_post", AsyncMock(side_effect=ca.AiBusy(None)))
    assert await runner._draft_live_news(
        _Pool(), None, {"owner_id": 7, "channel_id": 8, "posts_per_day": 3}) is False
    q, args = executed[-1]
    assert "attempts-1" in q and args == ([5], 7, 8)
