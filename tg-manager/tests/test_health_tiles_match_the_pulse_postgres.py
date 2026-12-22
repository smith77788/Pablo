"""Плитки здоровья на разных экранах говорят то же, что единый пульс.

Найдено при разборе 22.12.2026 (S4, единый источник здоровья): командный
центр считал здоровье сам, по trust_score и flood_count_7d. Свежий бан или
ограничение из restriction_events он не видел, и аккаунт, который пульс уже
держит в карантине (операции его не берут), числился там «здоровым ≥70».
Главная при этом показывала другой процент для того же флота.

Здесь на живом Postgres: у владельца два аккаунта с полным доверием, один из
них с критическим ограничением сегодня. Командный центр обязан показать
одного здорового и одного в карантине, а средний процент — ровно тот, что
на главной.

Та же ошибка была на панели аналитики: плитка «Под риском» считала
trust_score < 0.3 и не видела аккаунта на активном кулдауне, а вела на экран
здоровья, где он под риском.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993881


@pytest.mark.skipif(not DSN, reason="нужен INFRAGRAM_TEST_DSN (живой Postgres)")
def test_command_center_health_is_the_dashboard_pulse():
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import infra_memory
    from services import mini_app_api as M

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        try:
            await pool.execute("DELETE FROM restriction_events WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
            ins = ("INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, "
                   "acc_status, trust_score) VALUES($1, $2, 'synthetic', TRUE, 'active', 1.0) "
                   "RETURNING id")
            await pool.fetchval(ins, OWNER, "+10000993881")
            banned = await pool.fetchval(ins, OWNER, "+10000993882")
            await pool.execute(
                "INSERT INTO restriction_events(owner_id, account_id, event_type, severity) "
                "VALUES($1, $2, 'account_banned', 'critical')", OWNER, banned)
            infra_memory.drop_health_summary(OWNER)

            orig = M._get_uid
            M._get_uid = lambda r: OWNER
            try:
                app = web.Application()
                M.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    visual = await (await client.get("/api/miniapp/dashboard/visual")).json()
                    main = await (await client.get("/api/miniapp/dashboard")).json()
            finally:
                M._get_uid = orig
            return visual, main
        finally:
            await pool.execute("DELETE FROM restriction_events WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
            await pool.close()

    visual, main = asyncio.run(go())
    health = visual["health"]
    assert health["bad"] == 1, f"аккаунт с баном не в карантине: {health}"
    assert health["good"] == 1, health
    assert health["avg"] == main["acc_health"], (
        f"командный центр {health['avg']}%, главная {main['acc_health']}%")


@pytest.mark.skipif(not DSN, reason="нужен INFRAGRAM_TEST_DSN (живой Postgres)")
def test_analytics_at_risk_tile_is_the_pulse_verdict():
    import asyncpg
    from services import infra_memory
    from services.analytics_dashboard import get_dashboard_stats

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        try:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
            await pool.execute(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, acc_status, "
                "trust_score, cooldown_until) VALUES($1, '+10000993883', 'synthetic', TRUE, "
                "'cooldown', 0.9, NOW() + INTERVAL '2 hours')", OWNER)
            infra_memory.drop_health_summary(OWNER)
            stats = await get_dashboard_stats(pool, OWNER)
            pulse = await infra_memory.get_account_health_summary(pool, OWNER)
            return stats, pulse
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
            infra_memory.drop_health_summary(OWNER)
            await pool.close()

    stats, pulse = asyncio.run(go())
    assert pulse["at_risk"] == 1, pulse
    assert stats["health"]["accounts_at_risk"] == 1, (
        "аккаунт на кулдауне под риском на экране здоровья, а плитка его не считает")
