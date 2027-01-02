"""Запросы «что сейчас» экранов разделов бота принимает настоящая база.

Сводки разделов «Аккаунты», «Каналы и боты», «Сообщения» и «Аудитория»
(`botmother_menu._section_live`) проверены на заглушке, а заглушка SQL не
исполняет: опечатка в колонке или неверный тип означали бы, что сводка молча
пропадает у всех (сбой глушится, раздел показывается без неё). Здесь каждый
запрос идёт в живой Postgres на своих строках и отдаёт верные числа.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993871
BOT_ID = 9938710001


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _with_pool(fn):
    import asyncpg

    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
    try:
        await _clean(pool)
        return await fn(pool)
    finally:
        await _clean(pool)
        await pool.close()


async def _clean(pool):
    # Владелец 993871 общий с двумя соседними файлами (уведомления, модуль
    # здоровья): их боты, оставленные в той же базе, делали «2 бота» вместо
    # одного. Чистим всех ботов владельца, а не только своего.
    await pool.execute(
        "DELETE FROM broadcasts WHERE bot_id IN "
        "(SELECT bot_id FROM managed_bots WHERE added_by=$1) OR bot_id=$2", OWNER, BOT_ID)
    await pool.execute("DELETE FROM managed_bots WHERE added_by=$1 OR bot_id=$2", OWNER, BOT_ID)
    for t in ("dm_campaigns", "parser_runs", "parsed_audiences", "tg_accounts", "managed_channels"):
        await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWNER)


@pytest.fixture(autouse=True)
def _need_db():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")


def test_section_live_queries_run_on_real_schema(monkeypatch):
    from bot.handlers import botmother_menu as bm

    # Кампании в личку живут в мини-аппе (25.12.2026): их кнопка — дверь туда,
    # и без адреса приложения её нет.
    monkeypatch.setattr(bm, "_APP_URL", "https://app.example/miniapp/")

    async def body(pool):
        await pool.execute(
            "INSERT INTO managed_bots (bot_id, token, username, added_by) VALUES ($1,'x','b993871',$2)",
            BOT_ID, OWNER,
        )
        await pool.execute(
            "INSERT INTO broadcasts (bot_id, message_text, total_users, sent_count, failed_count, status, created_by)"
            " VALUES ($1,'t',100,30,5,'running',$2)", BOT_ID, OWNER,
        )
        await pool.execute(
            "INSERT INTO dm_campaigns (owner_id, name, text_template, status, total_targets, sent_count)"
            " VALUES ($1,'Акция','t','paused',50,5)", OWNER,
        )
        run_id = await pool.fetchval(
            "INSERT INTO parser_runs (owner_id, source_type, source_ref, parse_type, status, total_saved, finished_at)"
            " VALUES ($1,'channel','cryptochat','members','done',2, now()) RETURNING id", OWNER,
        )
        for uid in (1, 2):
            await pool.execute(
                "INSERT INTO parsed_audiences (owner_id, source_type, parse_run_id, tg_user_id) VALUES ($1,'channel',$2,$3)",
                OWNER, run_id, uid,
            )
        return (
            run_id,
            await bm._section_live(pool, OWNER, "accounts"),
            await bm._section_live(pool, OWNER, "channels"),
            await bm._section_live(pool, OWNER, "messages"),
            await bm._section_live(pool, OWNER, "audience"),
        )

    run_id, accs, chans, msgs, aud = _run(_with_pool(body))
    assert "Аккаунтов пока нет" in accs[0]
    assert "1 бот · 0 каналов" in chans[0]
    assert [t for t, _ in msgs[1]] == ["📢 Рассылка идёт: 35 из 100", "⏸ «Акция» на паузе"]
    assert "open=section:messages" in msgs[1][1][1].url
    assert "2 человека в базе" in aud[0]
    assert aud[1][0][0] == "📨 Пригласить собранных из @cryptochat: 2"
    assert aud[1][0][1].pack() == f"inv:from_run:{run_id}"
