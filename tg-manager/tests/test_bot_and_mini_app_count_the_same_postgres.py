"""Бот и приложение показывают одни и те же числа флота и очереди.

Жалоба 07.12.2026: «бот и мини-апп отображают разные данные». Причина —
каждый экран бота считал «активные аккаунты» своим условием (`is_active`),
список аккаунтов бота называл «✅ Активен» аккаунт с отозванной сессией и
аккаунт на кулдауне, а очередь в боте не видела операций на паузе,
отложенных и ждущих подтверждения. Приложение же считает «Активные» общим
условием двери выбора (`ACTIVE_ACC_SQL`).

Здесь один флот из семи аккаунтов разной судьбы и очередь из семи
операций, и проверяется, что бот и приложение называют одни и те же числа.

Запуск: INFRAGRAM_TEST_DSN=postgresql://postgres@127.0.0.1:5433/<база>.
"""
from __future__ import annotations

import ast
import asyncio
import os
from pathlib import Path

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 990_771
ROOT = Path(__file__).resolve().parent.parent

# phone -> (is_active, session_str, acc_status, cooldown_until-SQL)
FLEET = {
    "+7771001": (True, "enc", "active", "NULL"),               # готов
    "+7771002": (True, "enc", "session_expired", "NULL"),      # сессия отозвана
    "+7771003": (True, "enc", "active", "now() + interval '1 day'"),  # кулдаун
    "+7771004": (True, "enc", "spamblock", "NULL"),
    "+7771005": (True, "enc", "frozen", "NULL"),
    "+7771007": (False, "enc", "active", "NULL"),              # выключен
    "+7771008": (True, "enc", "banned", "NULL"),
}


def _go(body):
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _main():
        try:
            p = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        except Exception as exc:
            pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
        try:
            await _clean(p)
            await body(p)
        finally:
            await _clean(p)
            await p.close()

    asyncio.run(_main())


async def _clean(p):
    await p.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE added_by=$1", OWNER)


async def _seed_fleet(p):
    for phone, (active, sess, status, cooldown) in FLEET.items():
        await p.execute(
            "INSERT INTO tg_accounts (owner_id, phone, is_active, session_str, acc_status, "
            f"cooldown_until) VALUES ($1, $2, $3, $4, $5, {cooldown})",
            OWNER, phone, active, sess, status)


def test_bot_ready_count_is_the_mini_app_active_chip():
    from database import db
    from services import owner_counts
    from services.mini_app_api import ACTIVE_ACC_SQL

    async def body(p):
        await _seed_fleet(p)
        # Чип «Активные N» приложения и срез, по которому идёт операция.
        chip = await p.fetchval(
            f"SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND {ACTIVE_ACC_SQL}", OWNER)
        fleet = await owner_counts.accounts(p, OWNER)
        assert chip == fleet["ready"] == 1, (chip, fleet)
        assert fleet["total"] == 7
        assert fleet["cooldown"] == 1
        assert fleet["restricted"] == 2          # spamblock + frozen
        assert fleet["session_expired"] == 1
        assert fleet["lost"] == 1                # banned
        assert fleet["off"] == 1

        # Списки бота судят по уже прочитанным строкам — по строке каждого
        # аккаунта вердикт обязан совпасть с условием приложения.
        truth = {r["phone"]: r["ready"] for r in await p.fetch(
            f"SELECT phone, ({ACTIVE_ACC_SQL}) AS ready FROM tg_accounts WHERE owner_id=$1",
            OWNER)}
        rows = await db.get_tg_accounts(p, OWNER)
        assert {r["phone"]: owner_counts.is_ready(r) for r in rows} == truth

    _go(body)


def test_bot_account_list_does_not_call_a_revoked_or_cooling_account_active():
    """Без фикса бот печатал «✅ Активен» на отозванной сессии и на кулдауне."""
    from bot.handlers import accounts as acc_screen
    from database import db

    async def body(p):
        await _seed_fleet(p)
        rows = {r["phone"]: r for r in await db.get_tg_accounts(p, OWNER)}
        shown = {ph: acc_screen._display_acc_status(r) for ph, r in rows.items()}
        assert shown["+7771001"] == "active"
        assert shown["+7771002"] == "session_expired", shown
        assert shown["+7771003"] == "cooldown", shown
        assert shown["+7771007"] == "archived"
        assert sum(1 for s in shown.values() if s == "active") == 1

    _go(body)


def test_bot_queue_sees_paused_scheduled_and_counts_failures_by_finish():
    from services import owner_counts

    async def body(p):
        for status, created, finished in (
            ("running", "now()", "NULL"),
            ("pending", "now()", "NULL"),
            ("scheduled", "now()", "NULL"),
            ("waiting_approval", "now()", "NULL"),
            ("paused", "now()", "NULL"),
            # Создана три дня назад, упала час назад — ошибка ЭТИХ суток.
            ("failed", "now() - interval '3 days'", "now() - interval '1 hour'"),
            # Упала три дня назад — не этих суток.
            ("failed", "now() - interval '4 days'", "now() - interval '3 days'"),
        ):
            await p.execute(
                "INSERT INTO operation_queue (owner_id, op_type, params, status, "
                f"created_at, finished_at) VALUES ($1, 'contacts_sync', '{{}}'::jsonb, $2, "
                f"{created}, {finished})", OWNER, status)
        ops = await owner_counts.operations(p, OWNER)
        assert ops["running"] == 1
        assert ops["pending"] == 1
        assert ops["queued"] == 3, ops        # pending + scheduled + waiting_approval
        assert ops["paused"] == 1, ops
        assert ops["in_flight"] == 5, ops
        assert ops["failed_24h"] == 1, ops

    _go(body)


def test_main_menu_line_counts_ready_accounts_on_a_live_database():
    """Строка главного меню бота: «N аккаунтов» = чип «Активные» приложения."""
    from bot.handlers import botmother_menu as bm

    async def body(p):
        await _seed_fleet(p)
        await p.execute(
            "INSERT INTO operation_queue (owner_id, op_type, params, status) "
            "VALUES ($1, 'contacts_sync', '{}'::jsonb, 'running')", OWNER)
        row = await p.fetchrow(bm._main_stats_sql(), OWNER)
        assert row["active_accs"] == 1, dict(row)   # раньше: 6 включённых
        assert row["in_cooldown"] == 1
        assert row["running_ops"] == 1
        assert row["today_ops"] == 1

    _go(body)


def test_bot_section_does_not_count_a_deleted_bot():
    """Раздел «Каналы и боты» в боте считал и удалённых ботов; приложение — нет."""
    from bot.handlers import botmother_menu as bm

    async def body(p):
        await p.execute(
            "INSERT INTO managed_bots (bot_id, token, username, added_by) "
            "VALUES (9907710001, 'x771a', 'live771', $1)", OWNER)
        await p.execute(
            "INSERT INTO managed_bots (bot_id, token, username, added_by, deleted_at) "
            "VALUES (9907710002, 'x771b', 'gone771', $1, now())", OWNER)
        line, _ = await bm._section_live(p, OWNER, "channels")
        assert "1 бот " in line, line

    _go(body)


# ── Храповик: экраны бота не считают «активных» своим условием ─────────────

_BOT_SCREENS = {
    "bot/handlers/start.py": "cmd_stats",
    "bot/handlers/channel_ops.py": "cmd_ops",
    "bot/handlers/botmother_menu.py": "_section_live",
}


@pytest.mark.parametrize("rel,fn", sorted(_BOT_SCREENS.items()))
def test_bot_screen_takes_numbers_from_the_shared_counter(rel, fn):
    src = (ROOT / rel).read_text(encoding="utf-8")
    tree = ast.parse(src)
    body = next(ast.get_source_segment(src, n) for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == fn)
    assert "owner_counts" in body, (
        f"{rel}:{fn} снова считает аккаунты/операции своим запросом — числа "
        "разойдутся с приложением; берите services/owner_counts")


def test_main_menu_does_not_call_switched_on_accounts_active():
    src = (ROOT / "bot/handlers/botmother_menu.py").read_text(encoding="utf-8")
    assert "FILTER (WHERE ta.is_active = TRUE) AS active_accs" not in src
    assert "_oc.accounts_sql()" in src
