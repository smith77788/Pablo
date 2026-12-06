"""Прогресс операции — одно живое уведомление, а не новое на каждый процент.

ЖАЛОБА ВЛАДЕЛЬЦА: «Спам уведомлениями о каждых нескольких % операции». На
экране «Уведомления» одна операция (#929 scan_owned_bots) занимала шесть
строк подряд: 75%, 70%, 50%, 25%, 20%, 0% — и за ними терялось всё
остальное. В личке бота это шесть сообщений.

Разрыв был в том, что состояние («идёт, сделано 40%») отправлялось как
событие («произошло вот что»). События накапливаются по определению.
Теперь у прогона есть `live_key` (schema_v388): строка ленты одна и
обновляется на месте, сообщение в личке правится.

Живая база обязательна: «одна строка» держит частичный уникальный индекс
(owner_id, live_key) и `ON CONFLICT` по нему — на заглушке пула проверка
подтвердила бы форму кода, а не то, что вторая запись действительно не
создаёт вторую строку.

Запуск: INFRAGRAM_TEST_DSN=postgresql://postgres@127.0.0.1:5433/ci2 pytest …
"""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 990871
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


class _Bot:
    """Бот, который помнит, что отправил и что правил."""

    def __init__(self):
        self.sent: list[str] = []
        self.edited: list[tuple[int, str]] = []
        self._next_id = 5000

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(text)
        self._next_id += 1
        return type("M", (), {"message_id": self._next_id})()

    async def edit_message_text(self, *, chat_id, message_id, text, **kw):
        self.edited.append((int(message_id), text))
        return True


def _run(body):
    async def go():
        import asyncpg

        from database import db

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def clean():
            await pool.execute("DELETE FROM notification_feed WHERE owner_id=$1", OWNER)
            # Кулдаун уведомлений живёт в процессе: без сброса второй тест
            # получил бы «придержано анти-спамом» вместо отправки.
            db._notify_cooldown.clear()
        try:
            await clean()
            return await body(pool, db)
        finally:
            try:
                await clean()
            finally:
                await pool.close()

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(go())
    finally:
        loop.close()


@live
def test_six_progress_ticks_are_one_row_and_one_message():
    async def body(pool, db):
        bot = _Bot()
        for pct in (0, 20, 25, 50, 70, 75):
            ok = await db.notify_if_enabled(
                pool, bot, OWNER, "op_complete",
                f"⏳ <b>Операция #929</b> — {pct}%",
                dedup_key="progress:929", live_key="op-progress:929")
            assert ok is True, pct

        rows = await pool.fetch(
            "SELECT text, live_key, tg_message_id FROM notification_feed "
            "WHERE owner_id=$1", OWNER)
        assert len(rows) == 1, [r["text"] for r in rows]
        assert "75%" in rows[0]["text"], rows[0]["text"]
        assert rows[0]["live_key"] == "op-progress:929"

        # В личке — одно сообщение, остальные пять его правки.
        assert len(bot.sent) == 1, bot.sent
        assert len(bot.edited) == 5, bot.edited
        assert bot.edited[-1][0] == rows[0]["tg_message_id"]
        assert "75%" in bot.edited[-1][1]

    _run(body)


@live
def test_a_live_row_does_not_shout_unread_again_every_tick():
    """Владелец прочитал — следующий процент не делает строку непрочитанной.

    Иначе спам вернулся бы значком: красная точка каждые полминуты об одном
    и том же деле.
    """
    async def body(pool, db):
        bot = _Bot()
        await db.notify_if_enabled(pool, bot, OWNER, "op_complete",
                                   "⏳ <b>Операция #930</b> — 10%",
                                   live_key="op-progress:930")
        await pool.execute(
            "UPDATE notification_feed SET read_at=now() WHERE owner_id=$1", OWNER)
        await db.notify_if_enabled(pool, bot, OWNER, "op_complete",
                                   "⏳ <b>Операция #930</b> — 40%",
                                   live_key="op-progress:930")
        row = await pool.fetchrow(
            "SELECT text, read_at FROM notification_feed WHERE owner_id=$1", OWNER)
        assert "40%" in row["text"]
        assert row["read_at"] is not None, "живая строка снова стала непрочитанной"

    _run(body)


@live
def test_when_the_work_ends_the_live_row_goes():
    """Рядом с «завершена» не должен висеть её же процент."""
    async def body(pool, db):
        bot = _Bot()
        await db.notify_if_enabled(pool, bot, OWNER, "op_complete",
                                   "⏳ <b>Операция #931</b> — 80%",
                                   live_key="op-progress:931")
        assert await pool.fetchval(
            "SELECT COUNT(*) FROM notification_feed WHERE owner_id=$1", OWNER) == 1
        await db.notify_live_done(pool, OWNER, "op-progress:931")
        assert await pool.fetchval(
            "SELECT COUNT(*) FROM notification_feed WHERE owner_id=$1", OWNER) == 0

    _run(body)


@live
def test_the_feed_marks_a_live_row_as_happening_now():
    """Экран должен отличать состояние от события: «идёт сейчас», не «2 мин назад»."""
    async def body(pool, db):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from services import mini_app_api as M
        from services import mini_app_notifications as NF

        bot = _Bot()
        await db.notify_if_enabled(pool, bot, OWNER, "op_complete",
                                   "⏳ <b>Операция #932</b> — 30%",
                                   live_key="op-progress:932")
        await db._feed_record(pool, OWNER, "op_complete", "Операция #932 завершена", None)
        orig = M._get_uid
        M._get_uid = lambda r: OWNER
        app = web.Application()
        NF.setup_routes(app, pool)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            d = await (await client.get("/api/miniapp/notifications")).json()
            flags = {i["title"]: i["live"] for i in d["items"]}
            assert flags.get("Операция #932 завершена") is False, flags
            assert any(v for k, v in flags.items() if "30%" in k), flags
        finally:
            await client.close()
            M._get_uid = orig

    _run(body)


def test_the_monitor_sends_state_not_a_stream_of_events():
    """Исходники: монитор шлёт прогресс только живым ключом и без вех."""
    worker = (ROOT / "services" / "op_worker.py").read_text(encoding="utf-8")
    m = re.search(r"async def _progress_monitor\(.*?\nasync def _finish_poisoned_op", worker, re.S)
    assert m, "монитор прогресса не найден"
    body = m.group(0)
    sends = body.count("db.notify_if_enabled(")
    assert sends == body.count("live_key=live_key"), (
        "в мониторе осталась отправка прогресса БЕЗ live_key — она снова будет "
        "плодить строку на каждый процент")
    for mark in ("_progress_milestones", "milestone:{op_id}", "op-milestone:"):
        assert mark not in body, (
            f"вехи 25/50/75% вернулись ({mark}): это отдельные сообщения об одном "
            "и том же деле")
    assert "notify_live_done(" in body, (
        "живая строка не убирается на выходе — рядом с «завершена» останется процент")
