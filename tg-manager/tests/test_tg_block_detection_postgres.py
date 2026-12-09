"""Блокировки Telegram на живой базе: запросы, которые заглушка не исполняет.

* отметка ставится один раз (время первой блокировки не переписывается) и
  снимается, когда Telegram блокировку убрал;
* подсчёт волны складывает заблокированные каналы, пропавшие каналы и
  мёртвых ботов за окно, пишет волну один раз и не повторяет её на том же числе;
* список каналов отдаёт метку блокировки, автопостинг и публикация
  заблокированный канал не берут.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 994021
CH = 994021000

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(_clean(p))
    _run(p.close())


async def _clean(p):
    await p.execute("DELETE FROM managed_channels WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM removed_channels WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE added_by=$1", OWNER)
    await p.execute("DELETE FROM tg_block_waves WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM va_channel_admin WHERE owner_id=$1", OWNER)


async def _add_channels(p, n):
    for i in range(1, n + 1):
        await p.execute(
            "INSERT INTO managed_channels (owner_id, acc_id, channel_id, title, type) "
            "VALUES ($1, 1, $2, $3, 'channel')", OWNER, CH + i, f"Канал {i}")


def test_mark_is_set_once_and_cleared(pool):
    from services import tg_block_watch as w
    _run(_clean(pool))
    _run(_add_channels(pool, 1))
    assert _run(w.mark_channel_blocked(pool, OWNER, CH + 1, "спам")) is True
    first = _run(pool.fetchval(
        "SELECT tg_blocked_at FROM managed_channels WHERE channel_id=$1", CH + 1))
    assert _run(w.mark_channel_blocked(pool, OWNER, CH + 1, "нарушение правил Telegram")) is False
    row = _run(pool.fetchrow(
        "SELECT tg_blocked_at, tg_block_reason FROM managed_channels WHERE channel_id=$1",
        CH + 1))
    assert row["tg_blocked_at"] == first, "время первой блокировки переписано"
    assert row["tg_block_reason"] == "нарушение правил Telegram"
    assert _run(w.clear_channel_blocked(pool, OWNER, CH + 1)) is True
    assert _run(w.clear_channel_blocked(pool, OWNER, CH + 1)) is False


def test_wave_counts_channels_and_bots_and_is_not_repeated(pool):
    from services import tg_block_watch as w
    from database import db
    _run(_clean(pool))
    _run(_add_channels(pool, 2))
    for i in (1, 2):
        _run(w.mark_channel_blocked(pool, OWNER, CH + i, "спам"))
    _run(pool.execute(
        "INSERT INTO removed_channels (owner_id, channel_id, reason, title) "
        "VALUES ($1, $2, 'gone', 'Пропавший')", OWNER, CH + 50))
    _run(pool.execute(
        "INSERT INTO managed_bots (token, bot_id, username, is_active, added_by, "
        "last_error, last_error_at, fail_streak) "
        "VALUES ('tgb-test-token', $1, 'deadbot', FALSE, $2, 'unauthorized', now(), 5)",
        OWNER * 10, OWNER))

    sent: list = []

    async def _notify(*a, **k):
        sent.append(a[4])
        return True

    orig = db.notify_if_enabled
    db.notify_if_enabled = _notify
    try:
        wave = _run(w.check_wave(pool, None, OWNER))
        again = _run(w.check_wave(pool, None, OWNER))
    finally:
        db.notify_if_enabled = orig
    assert wave and wave["total"] == 4
    assert (wave["blocked_channels"], wave["lost_channels"], wave["dead_bots"]) == (2, 1, 1)
    assert "Канал 1" in wave["names"] and "@deadbot" in wave["names"]
    assert again is None, "та же волна объявлена второй раз"
    assert len(sent) == 1 and "Упало 4 ресурса разом" in sent[0]

    summary = _run(w.block_summary(pool, OWNER))
    assert summary["blocked"] == 2 and summary["wave"]["total"] == 4


def test_list_autopost_and_publish_respect_the_block(pool):
    from services import channel_admin_runner, op_worker, tg_block_watch as w
    from services.mini_app_api import _CHANNELS_ONE_ROW_SQL
    _run(_clean(pool))
    _run(_add_channels(pool, 2))
    _run(w.mark_channel_blocked(pool, OWNER, CH + 1, "спам"))

    rows = _run(pool.fetch(
        f"WITH visible AS ({_CHANNELS_ONE_ROW_SQL}) "
        "SELECT channel_id, tg_blocked_at, tg_block_reason FROM visible "
        "WHERE owner_id=$1 ORDER BY channel_id", OWNER))
    got = {r["channel_id"]: r["tg_block_reason"] for r in rows}
    assert got == {CH + 1: "спам", CH + 2: None}

    for i in (1, 2):
        _run(pool.execute(
            "INSERT INTO va_channel_admin (owner_id, channel_id, enabled) "
            "VALUES ($1, $2, TRUE)", OWNER, CH + i))
    picked = _run(channel_admin_runner._rows(pool, "owner_id=$1", OWNER))
    assert [int(a["channel_id"]) for a in picked] == [CH + 2], (
        "автопостинг взял заблокированный канал")

    assert _run(op_worker._tg_blocked_channel_ids(pool, OWNER, [CH + 1, CH + 2])) == {CH + 1}


def test_replacement_hands_over_autoposting(pool):
    from services import tg_block_watch as w
    _run(_clean(pool))
    _run(_add_channels(pool, 2))
    _run(pool.execute("UPDATE managed_channels SET about='Описание' "
                      "WHERE owner_id=$1 AND channel_id=$2", OWNER, CH + 1))
    _run(w.mark_channel_blocked(pool, OWNER, CH + 1, "спам"))
    _run(pool.execute(
        "INSERT INTO va_channel_admin (owner_id, channel_id, enabled, topic, last_error) "
        "VALUES ($1, $2, TRUE, 'Новости Казани', 'старая ошибка')", OWNER, CH + 1))

    assert _run(w.adopt_replacement(pool, OWNER, CH + 1, CH + 2)) is True
    old = _run(pool.fetchrow(
        "SELECT tg_replaced_by FROM managed_channels WHERE channel_id=$1", CH + 1))
    assert old["tg_replaced_by"] == CH + 2
    new_about = _run(pool.fetchval(
        "SELECT about FROM managed_channels WHERE channel_id=$1", CH + 2))
    assert new_about == "Описание"
    rows = {r["channel_id"]: r for r in _run(pool.fetch(
        "SELECT channel_id, enabled, topic, last_error, next_post_at "
        "FROM va_channel_admin WHERE owner_id=$1", OWNER))}
    assert rows[CH + 1]["enabled"] is False, "старый канал продолжит вести себя"
    assert rows[CH + 2]["enabled"] is True and rows[CH + 2]["topic"] == "Новости Казани"
    assert rows[CH + 2]["last_error"] is None and rows[CH + 2]["next_post_at"] is not None


def test_pending_replacement_is_found(pool):
    from services import operation_bus, tg_block_watch as w
    _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))
    assert _run(w.pending_replacement_op(pool, OWNER, CH + 1)) is None
    op_id = _run(operation_bus.submit(
        pool, OWNER, "bulk_create_channels",
        {"account_ids": [1], "title": "Канал", "channel_count": 1,
         "replaces_channel_id": CH + 1}, total_items=1))
    try:
        assert _run(w.pending_replacement_op(pool, OWNER, CH + 1)) == op_id
        assert _run(w.pending_replacement_op(pool, OWNER, CH + 2)) is None
    finally:
        _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))


def test_full_check_marks_on_live_db(pool):
    from services import tg_block_watch as w
    _run(_clean(pool))
    _run(_add_channels(pool, 2))
    _run(w.sync_partial(pool, OWNER, {CH + 1: "спам — только iOS"}, [CH + 2]))
    assert _run(w.set_search_hidden(pool, OWNER, CH + 2, True)) is True
    assert _run(w.set_search_hidden(pool, OWNER, CH + 2, True)) is False
    rows = {r["channel_id"]: r for r in _run(pool.fetch(
        "SELECT channel_id, tg_partial_reason, tg_search_hidden_at FROM managed_channels "
        "WHERE owner_id=$1", OWNER))}
    assert rows[CH + 1]["tg_partial_reason"] == "спам — только iOS"
    assert rows[CH + 2]["tg_search_hidden_at"] is not None
    _run(w.sync_partial(pool, OWNER, {}, [CH + 1]))
    assert _run(pool.fetchval("SELECT tg_partial_reason FROM managed_channels "
                              "WHERE channel_id=$1", CH + 1)) is None

    _run(pool.execute(
        "INSERT INTO managed_bots (token, bot_id, username, added_by) "
        "VALUES ('tgb-test-token-2', $1, 'livebot', $2)", OWNER * 10 + 1, OWNER))
    assert _run(w.mark_bot_blocked(pool, OWNER, OWNER * 10 + 1, "спам")) is True
    assert _run(w.mark_bot_blocked(pool, OWNER, OWNER * 10 + 1, "спам")) is False
    counts = _run(pool.fetchrow(w._WAVE_COUNTS_SQL, OWNER, 60, 3))
    assert counts["dead_bots"] == 1, "заблокированный бот с живым токеном не попал в волну"
    assert _run(w.clear_bot_blocked(pool, OWNER, OWNER * 10 + 1)) is True


def test_due_owners_skip_recently_checked(pool):
    from services import operation_bus, tg_block_watch as w
    _run(_clean(pool))
    _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))
    _run(_add_channels(pool, 1))
    due = lambda: {int(r["owner_id"]) for r in _run(pool.fetch(w._DUE_OWNERS_SQL, 24, 100000))}  # noqa: E731
    assert OWNER in due()
    _run(operation_bus.submit(pool, OWNER, "check_owned_restrictions",
                              {"owner_id": OWNER, "scheduled": True}, total_items=1))
    try:
        assert OWNER not in due(), "проверка поставлена второй раз за сутки"
    finally:
        _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))
