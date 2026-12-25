"""Темы уведомлений на живой базе: запросы notify_topics и очередь доставки.

Заглушка пула SQL не исполняет, а здесь всё держится на запросах: тема
запоминается один раз (ON CONFLICT), проект находится по аккаунту и по
операции (jsonb-параметры), а строка очереди доставки помнит ветку проекта.
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest
from services import notify_outbox
from services import notify_topics as T

pytestmark = pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"),
                                reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
OWNER = 994512


class _Bot:
    def __init__(self):
        self.created, self.sent, self._n = [], [], 500

    async def create_forum_topic(self, chat_id, name, icon_color=None):
        self._n += 1
        self.created.append(name)
        return SimpleNamespace(message_thread_id=self._n)

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw.get("message_thread_id")))
        return SimpleNamespace(message_id=len(self.sent))


@pytest.mark.asyncio
async def test_topics_project_and_outbox_on_a_real_database():
    import asyncpg

    T.invalidate()
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        async def cleanup():
            await pool.execute("DELETE FROM notification_topic_threads WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM notification_topic_settings WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM notification_outbox WHERE user_id=$1", OWNER)
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)

        await cleanup()
        try:
            await pool.execute(
                "INSERT INTO notification_topic_settings (owner_id, mode) VALUES ($1, 'dm')", OWNER)
            aid = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, project) "
                "VALUES ($1, 'fixture-topics', 'no-session', true, ' Магазин  обуви ') RETURNING id",
                OWNER)
            op_id = await pool.fetchval(
                "INSERT INTO operation_queue(owner_id, op_type, params) VALUES ($1, 'bulk_join', $2::jsonb) "
                "RETURNING id", OWNER, json.dumps({"account_ids": [aid]}))
            bot = _Bot()
            await T.send(pool, bot, OWNER, "leads", "лид 1")
            await T.send(pool, bot, OWNER, "leads", "лид 2")
            await T.send(pool, bot, OWNER, "op_complete", "итог", link={"fn": "openOpDetail", "arg": op_id})
            assert bot.created == ["💰 Торговля и лиды", "🗂 Магазин обуви"]
            bot.sent = [m for m in bot.sent if not m[1].startswith("📌")]  # подсказки новых тем
            assert bot.sent[0][2] == bot.sent[1][2] != bot.sent[2][2]
            rows = await pool.fetch(
                "SELECT topic_key FROM notification_topic_threads WHERE owner_id=$1 ORDER BY topic_key", OWNER)
            assert [r["topic_key"] for r in rows] == ["c:sales", "p:acc:магазин обуви"]

            # Повтор после сбоя сети приходит в ту же ветку проекта.
            project = await T.outbox_project(pool, OWNER, None, {"fn": "openAccount", "arg": aid})
            assert await notify_outbox.enqueue(pool, OWNER, "restriction", "аккаунт ограничен",
                                               error="Bad Gateway", project=project)
            await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=$1", OWNER)
            assert await notify_outbox.deliver_once(pool, bot) >= 1
            assert bot.sent[-1][2] == bot.sent[2][2]
            assert "Сбои и защита" in bot.sent[-1][1]

            # Виды по выбору владельца: снятый вид идёт в личку без темы.
            await pool.execute("UPDATE notification_topic_settings SET categories=ARRAY['sales'] "
                               "WHERE owner_id=$1", OWNER)
            T.invalidate(OWNER)
            assert (await T.load_settings(pool, OWNER))["categories"] == frozenset({"sales"})
            await T.send(pool, bot, OWNER, "reports", "сводка")
            assert bot.sent[-1][2] is None
            # Явный вид переживает очередь доставки.
            assert await notify_outbox.enqueue(pool, OWNER, "op_complete", "прокси умер",
                                               error="Bad Gateway", topic="sales")
            row = await pool.fetchrow("SELECT topic FROM notification_outbox WHERE user_id=$1", OWNER)
            assert row["topic"] == "sales"
            # Сброс забывает темы чата.
            assert await T.forget_threads(pool, OWNER, OWNER) == 2
        finally:
            await cleanup()
            T.invalidate()


@pytest.mark.asyncio
async def test_topic_modes_digest_and_counts_on_a_real_database():
    import asyncpg

    T.invalidate()
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        async def cleanup():
            for table in ("notification_topic_threads", "notification_topic_settings",
                          "notification_topic_held", "notification_topic_counts"):
                await pool.execute(f"DELETE FROM {table} WHERE owner_id=$1", OWNER)

        await cleanup()
        try:
            await pool.execute(
                "INSERT INTO notification_topic_settings (owner_id, mode) VALUES ($1, 'dm')", OWNER)
            assert await T.set_topic_mode(pool, OWNER, "c:stats", "batch")
            assert await T.set_topic_mode(pool, OWNER, "c:advice", "quiet")
            s = await T.load_settings(pool, OWNER)
            assert s["topic_modes"] == {"c:stats": "batch", "c:advice": "quiet"}
            bot = _Bot()

            assert await T.send(pool, bot, OWNER, "reports", "<b>отчёт 1</b>") is T.HELD
            assert await T.send(pool, bot, OWNER, "reports", "отчёт 2", parse_mode=None) is T.HELD
            await T.send(pool, bot, OWNER, "advice", "совет")
            stats_thread = await T._get_thread(pool, OWNER, OWNER, "c:stats")
            assert stats_thread
            assert await T.key_for_thread(pool, OWNER, OWNER, stats_thread) == "c:stats"

            # Час не вышел — сводка ждёт.
            assert await T.flush_due(pool, bot) == 0
            # Вышел — одна сводка в тему, отложенное убрано.
            assert await T.flush_due(pool, bot, every_s=0) == 1
            chat, text, thread = bot.sent[-1]
            assert (chat, thread) == (OWNER, stats_thread)
            assert "2 уведомления" in text and "<b>отчёт 1</b>" in text and "отчёт 2" in text
            assert await pool.fetchval(
                "SELECT count(*) FROM notification_topic_held WHERE owner_id=$1", OWNER) == 0

            # Сводку сменили на «со звуком» — отложенное уходит сразу, не дожидаясь часа.
            assert await T.send(pool, bot, OWNER, "reports", "отчёт 3") is T.HELD
            assert await T.set_topic_mode(pool, OWNER, "c:stats", "loud")
            assert await T.flush_due(pool, bot) == 1
            assert (await T.load_settings(pool, OWNER))["topic_modes"] == {"c:advice": "quiet"}

            counts = await T.counts_24h(pool, OWNER)
            assert counts["c:stats"] >= 3 and counts["c:advice"] == 1
        finally:
            await cleanup()
            T.invalidate()
