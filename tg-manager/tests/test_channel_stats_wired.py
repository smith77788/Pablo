"""Фабрики/каналы: channel_service подключён — posts_published в карточке."""
from __future__ import annotations

import asyncio
import os

from services import channel_service

from tests.miniapp_source import api_function, api_source
from tests.miniapp_source import miniapp_source
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _FakePool:
    def __init__(self, row=None, count=7):
        self._row = row
        self._count = count

    async def fetchrow(self, q, *a):
        if "managed_channels" in q:
            return self._row
        if "COUNT(*)" in q:
            return {"cnt": self._count}
        return None


def test_get_channel_stats_counts_posts():
    pool = _FakePool(row={"title": "T", "username": "u", "added_at": None}, count=12)
    res = asyncio.run(channel_service.get_channel_stats(pool, 1, 1))
    assert res["posts_published"] == 12
    assert res["title"] == "T" and res["username"] == "u"


def test_channel_detail_returns_posts_published():
    window = api_function("channel_detail")
    assert "channel_service.get_channel_stats" in window
    assert '"posts_published"' in window


def test_frontend_shows_posts_published():
    html = miniapp_source()
    assert "d.posts_published" in html
    assert "Успешных записей о публикациях" in html


def test_channel_service_no_longer_marked_orphan():
    src = open(os.path.join(ROOT, "services", "channel_service.py"), encoding="utf-8").read()
    assert "СТАТУС: НЕ ПОДКЛЮЧЁН" not in src


def test_channel_stats_unknown_on_failed_or_invalid_count(caplog):
    from unittest.mock import AsyncMock
    import logging

    async def run():
        row = {"title": "T", "username": "u", "added_at": None}
        for result in (OSError("fixture private storage error"), None, {}, {"cnt": None},
                       {"cnt": False}, {"cnt": -1}, {"cnt": "0"}):
            pool = AsyncMock()
            pool.fetchrow.side_effect = [row, result]
            res = await channel_service.get_channel_stats(pool, 1, 1)
            assert res["posts_published"] is None, repr(result)
        for n in (0, 12):
            pool = _FakePool(row=row, count=n)
            assert (await channel_service.get_channel_stats(pool, 1, 1))["posts_published"] == n

    with caplog.at_level(logging.WARNING):
        asyncio.run(run())
    assert "fixture private storage error" not in caplog.text


def test_channel_stats_missing_owner_row_never_reads_journal():
    from unittest.mock import AsyncMock

    pool = AsyncMock()
    pool.fetchrow.return_value = None
    assert asyncio.run(channel_service.get_channel_stats(pool, 1, 1))["posts_published"] is None
    assert pool.fetchrow.await_count == 1
