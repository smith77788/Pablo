"""The current owner's toggle controls delivery, even for buffered notices."""
from __future__ import annotations

import datetime as dt
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest

from services import quiet_hours as qh

DSN = os.getenv("INFRAGRAM_TEST_DSN")
NOW = dt.datetime(2026, 11, 3, 10, tzinfo=dt.timezone.utc)
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not DSN, reason="needs disposable PostgreSQL")]


async def _schema(conn):
    # Temporary tables deliberately omit newer prefs, including reports.
    # An unrelated boolean setting must never become a notification toggle.
    await conn.execute("""
        CREATE TEMP TABLE notification_settings (
            user_id bigint PRIMARY KEY, quiet_enabled boolean DEFAULT false,
            quiet_start smallint DEFAULT 23, quiet_end smallint DEFAULT 8,
            tz text DEFAULT 'UTC', digest_only boolean DEFAULT false,
            digest_hour smallint DEFAULT 9, last_digest_at timestamptz,
            op_complete boolean DEFAULT true);
        CREATE TEMP TABLE notification_held (
            id bigserial PRIMARY KEY, user_id bigint NOT NULL,
            pref text NOT NULL, text text NOT NULL,
            created_at timestamptz DEFAULT now() NOT NULL);
    """)


async def _queue(conn, uid, pref, text):
    return await conn.fetchval("""INSERT INTO notification_held(user_id,pref,text)
                                   VALUES($1,$2,$3) RETURNING id""", uid, pref, text)


async def test_flush_uses_owner_toggle_at_due_time_preserves_defaults_and_counts():
    conn = await asyncpg.connect(DSN)
    try:
        await _schema(conn)
        await conn.execute("""INSERT INTO notification_settings(user_id,quiet_enabled)
                              VALUES (1,true),(2,false)""")
        await _queue(conn, 1, "op_complete", "hidden-completion")
        await _queue(conn, 1, "reports", "report-from-old-schema")
        await _queue(conn, 1, "digest_only", "unknown-pref-default")
        await conn.execute("UPDATE notification_settings SET op_complete=false WHERE user_id=1")
        bot = AsyncMock()
        not_due = NOW.replace(hour=2)
        assert await qh.flush_once(conn, bot, not_due) == 0
        assert await conn.fetchval("SELECT count(*) FROM notification_held") == 3
        await _queue(conn, 2, "op_complete", "other-owner-completion")
        await _queue(conn, 3, "op_complete", "owner-without-settings")
        assert await qh.flush_once(conn, bot, NOW) == 3
        sent = dict((call.args[0], call.args[1]) for call in bot.send_message.await_args_list)
        assert "hidden-completion" not in sent[1]
        assert "уведомлений: 2" in sent[1]
        assert "report-from-old-schema" in sent[1]
        assert "unknown-pref-default" in sent[1]
        assert "other-owner-completion" in sent[2]
        assert "owner-without-settings" in sent[3]
        assert await conn.fetchval("SELECT count(*) FROM notification_held") == 0
    finally:
        await conn.close()


async def test_report_rechecks_after_settings_snapshot_and_preserves_later_rows(monkeypatch):
    conn = await asyncpg.connect(DSN)
    try:
        await _schema(conn)
        await conn.execute("INSERT INTO notification_settings(user_id,digest_only) VALUES (1,true),(2,true)")
        await _queue(conn, 1, "reports", "allowed-report")
        examined_high_water = await _queue(conn, 1, "op_complete", "discarded-completion")
        other_id = await _queue(conn, 2, "op_complete", "other-owner-id")
        settings = qh._settings

        async def change_after_snapshot(pool, uid):
            old = await settings(pool, uid)
            await pool.execute("UPDATE notification_settings SET op_complete=false WHERE user_id=$1", uid)
            return old

        monkeypatch.setattr(qh, "_settings", change_after_snapshot)
        section, max_id = await qh.take_daily_section(conn, 1, NOW)
        assert "allowed-report" in section
        assert "discarded-completion" not in section and "other-owner-id" not in section
        assert "уведомлений: 1" in section
        assert max_id == examined_high_water
        later_id = await _queue(conn, 1, "reports", "next-report")
        await qh.mark_daily_sent(conn, 1, max_id, NOW)
        assert [r["id"] for r in await conn.fetch("SELECT id FROM notification_held ORDER BY id")] == [
            other_id, later_id,
        ]
        assert await conn.fetchval("SELECT last_digest_at FROM notification_settings WHERE user_id=1") == NOW
    finally:
        await conn.close()


@pytest.mark.parametrize("report", [False, True])
async def test_all_disabled_consumes_only_due_owner_queue_without_marking_digest(report):
    conn = await asyncpg.connect(DSN)
    try:
        await _schema(conn)
        await conn.execute("INSERT INTO notification_settings(user_id,digest_only,op_complete) "
                           "VALUES (1,$1,false),(2,true,true)", report)
        await _queue(conn, 1, "op_complete", "do-not-deliver-later")
        other_id = await _queue(conn, 2, "op_complete", "untouched")
        bot = AsyncMock()
        if report:
            assert await qh.take_daily_section(conn, 1, NOW) == (None, None)
        else:
            # Other owner's daily digest is not yet due.
            await conn.execute("UPDATE notification_settings SET digest_hour=23 WHERE user_id=2")
            assert await qh.flush_once(conn, bot, NOW) == 0
        bot.send_message.assert_not_awaited()
        assert [r["id"] for r in await conn.fetch("SELECT id FROM notification_held")] == [other_id]
        assert await conn.fetchval("SELECT last_digest_at FROM notification_settings WHERE user_id=1") is None
        await conn.execute("UPDATE notification_settings SET op_complete=true WHERE user_id=1")
        if report:
            assert await qh.take_daily_section(conn, 1, NOW) == (None, None)
        else:
            assert await qh.flush_once(conn, bot, NOW) == 0
    finally:
        await conn.close()


async def test_transient_failure_retries_mixed_batch_but_never_sends_disabled_text():
    conn = await asyncpg.connect(DSN)
    try:
        await _schema(conn)
        await conn.execute("INSERT INTO notification_settings(user_id,op_complete) VALUES (1,false)")
        await _queue(conn, 1, "reports", "allowed-report")
        await _queue(conn, 1, "op_complete", "disabled-completion")
        bot = AsyncMock()
        bot.send_message.side_effect = [TimeoutError("synthetic transport timeout"), None]
        assert await qh.flush_once(conn, bot, NOW) == 0
        assert await conn.fetchval("SELECT count(*) FROM notification_held") == 2
        assert await qh.flush_once(conn, bot, NOW) == 1
        assert await conn.fetchval("SELECT count(*) FROM notification_held") == 0
        for call in bot.send_message.await_args_list:
            assert "allowed-report" in call.args[1]
            assert "disabled-completion" not in call.args[1]
    finally:
        await conn.close()


async def test_all_disabled_cleanup_ignores_late_row_with_reserved_lower_id(monkeypatch):
    conn = await asyncpg.connect(DSN)
    try:
        await _schema(conn)
        await conn.execute("INSERT INTO notification_settings(user_id,op_complete) VALUES (1,false)")
        reserved_id = await conn.fetchval("SELECT nextval('notification_held_id_seq')")
        await _queue(conn, 1, "op_complete", "disabled-completion")
        real_read = qh._delivery_batch

        async def publish_reserved_row_after_snapshot(pool, uid, tz):
            rows, ids = await real_read(pool, uid, tz)
            # Models a concurrent transaction allocating an earlier sequence ID
            # but committing only after the digest read.
            await pool.execute("INSERT INTO notification_held(id,user_id,pref,text) "
                               "VALUES ($1,$2,'reports','late-allowed-report')", reserved_id, uid)
            return rows, ids

        monkeypatch.setattr(qh, "_delivery_batch", publish_reserved_row_after_snapshot)
        bot = AsyncMock()
        assert await qh.flush_once(conn, bot, NOW) == 0
        bot.send_message.assert_not_awaited()
        assert await conn.fetchval("SELECT id FROM notification_held") == reserved_id
    finally:
        await conn.close()
