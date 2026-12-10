"""Доверие понижают только баноопасные сигналы, а не безопасный отдых.

Жалоба владельца: Trust score держал флот на постоянной паузе и считал
БЕЗОПАСНЫЕ операции баноопасными. Две причины в `_recalculate_scores`:

  1. Любой `cooldown_until` ронял балл до 0.2 — а кулдаун ставит и
     предохранитель темпа на безопасной операции, и короткий FloodWait на
     минуту. 0.2 ниже критического порога ротации (0.3) и порога риска пульса
     (0.4): безопасная пауза читалась как риск бана, пульс светил «Под риском»,
     авто-ротация ставила 24–72ч кулдаун здоровому аккаунту.
  2. Коррекция ограниченных занижала до 0.3 ещё и `session_expired` — а это
     восстановимое состояние (переподключить сессию), а не риск бана; при живой
     строке сессии аккаунт рабочий, но держался под авто-ротацией бесконечно.

Тест идёт в живую базу: заглушка пула не считает SQL и не ловит ни то, ни
другое. Без фикса оба аккаунта получают заниженный балл — тест краснеет.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")
OWNER = 995417


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_safe_cooldown_and_session_expired_keep_trust():
    import asyncpg

    from services import trust_engine as te

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
            future = await pool.fetchval("SELECT NOW() + INTERVAL '1 hour'")

            # (a) здоровый аккаунт на безопасной паузе (кулдаун темпа) — 0 флудов
            cd_id = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, "
                "flood_count_7d, trust_score, acc_status, cooldown_until, added_at) "
                "VALUES($1,$2,'s',TRUE,0,0.5,'cooldown',$3,NOW()) RETURNING id",
                OWNER, "+79000000001", future)

            # (b) session_expired, но строка сессии на месте → эффективно рабочий
            se_id = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, "
                "flood_count_7d, trust_score, acc_status, added_at) "
                "VALUES($1,$2,'s',TRUE,0,0.5,'session_expired',NOW()) RETURNING id",
                OWNER, "+79000000002")

            # (c) спам-блок — настоящее баноопасное ограничение: должен остаться ≤0.3
            sb_id = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, "
                "flood_count_7d, trust_score, acc_status, added_at) "
                "VALUES($1,$2,'s',TRUE,0,0.9,'spamblock',NOW()) RETURNING id",
                OWNER, "+79000000003")

            await te._recalculate_scores(pool)

            rows = {r["id"]: r["trust_score"] for r in await pool.fetch(
                "SELECT id, trust_score FROM tg_accounts WHERE owner_id=$1", OWNER)}
            return rows, cd_id, se_id, sb_id
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
            await pool.close()

    rows, cd_id, se_id, sb_id = _run(_go())

    assert float(rows[cd_id]) > 0.6, (
        f"безопасный кулдаун уронил доверие до {rows[cd_id]} — пауза считается "
        "баноопасной, авто-ротация запрёт здоровый аккаунт")
    assert float(rows[se_id]) > 0.6, (
        f"session_expired с живой сессией занижен до {rows[se_id]} — рабочий "
        "аккаунт держится под авто-ротацией")
    assert float(rows[sb_id]) <= 0.3, (
        f"спам-блок НЕ ограничен ({rows[sb_id]}) — настоящее ограничение "
        "перестало понижать доверие")
