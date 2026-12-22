"""RUNBOOK §5 так, как его увидит оператор прода (R11, проверка 22.12.2026).

test_backup_restore_clean_db_postgres.py проводит архив через восстановление,
но обе базы там подняты одним db.create_pool(). На проде база проходит ещё и
стартовые хуки веба: mini_app_api.apply_inline_migrations добавляет столбцы
(managed_channels.last_post_at, platform_users.settings_json,
self_promo_templates.owner_id и другие). Здесь источник поднят так же, как
прод: миграции и инлайн-миграции веба.

Что нашла проверка:
1. Учение восстановления (restore_drill) на обычном бэкапе с аккаунтами
   никогда не проходит: бэкап по умолчанию не берёт operation_audit и
   dm_campaign_log (_DEFAULT_EXCLUDE), а учение требует их как журналы лимитов
   флота (_FLEET_BUDGET_LEDGERS). Автобэкап раз в неделю шлёт «⚠️ Учение не
   пройдено» на исправной базе. Тест — xfail(strict) до правки у B.
2. Если подготовить пустую базу одним create_pool() (RUNBOOK §5 шаг 2 так
   разрешает), восстановление прод-архива отказывает: «состав столбцов
   отличается». С полным стартом приложения (миграции + инлайн) проходит —
   это и закреплено вторым тестом; правка RUNBOOK или create_pool — у B.
Синтетические данные, без Telegram.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import pytest
from database import db
from services import db_backup as bk
from services import token_vault as tv

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = [pytest.mark.asyncio,
              pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")]

OWNER = 990_774
SESSION = "1BVtsR11-runbook-drill-synthetic-session-never-used"


def _dsn(name: str) -> str:
    uri = urlsplit(DSN)
    assert uri.hostname in {"127.0.0.1", "::1", "localhost"} and not uri.query
    return urlunsplit((uri.scheme, uri.netloc, "/" + name, "", ""))


@asynccontextmanager
async def _databases(*prefixes):
    admin = await asyncpg.connect(DSN)
    names = []
    try:
        for p in prefixes:
            names.append(f"{p}_{uuid4().hex}")
            await admin.execute(f"CREATE DATABASE {names[-1]}")
        yield names
    finally:
        try:
            for n in names:
                await admin.execute(f"DROP DATABASE IF EXISTS {n} WITH (FORCE)")
        finally:
            await admin.close()


async def _start(dsn: str, *, web: bool) -> asyncpg.Pool:
    """Старт как у приложения: миграции; web=True — плюс стартовые хуки веба."""
    original = db.DATABASE_URL
    try:
        db.DATABASE_URL = dsn
        pool = await db.create_pool()
    finally:
        db.DATABASE_URL = original
    if web:
        from services.mini_app_api import apply_inline_migrations
        await apply_inline_migrations(pool)
    return pool


async def _prod_like_backup(dsn: str) -> tuple[bytes, int]:
    pool = await _start(dsn, web=True)
    try:
        acc_id, created, _ = await db.upsert_tg_account(
            pool, OWNER, "+70000000774", SESSION, 774_001, "Учение", "runbook_drill")
        assert created
        archive = await bk.create_archive(pool)  # как автобэкап: исключения по умолчанию
    finally:
        await pool.close()
    return archive, acc_id


@pytest.mark.xfail(strict=True, reason=(
    "дефект для потока B (COORDINATION, Q → B 22.12): _DEFAULT_EXCLUDE не берёт "
    "operation_audit и dm_campaign_log, а restore_drill требует их как журналы "
    "лимитов флота — учение на любом бэкапе с аккаунтами не проходит"))
async def test_the_weekly_drill_passes_on_a_regular_backup():
    async with _databases("r11_src", "r11_dst") as (src, dst):
        archive, _ = await _prod_like_backup(_dsn(src))
        pool = await _start(_dsn(dst), web=True)
        try:
            report = await bk.restore_drill(pool, archive)
        finally:
            await pool.close()
        assert not report["mismatched"] and not report["skipped"], report
        assert report["ok"], (
            "учение восстановления не прошло на исправной базе: "
            f"журналы лимитов флота {report.get('missing_fleet_budget_ledgers')}")


async def test_a_prod_like_backup_restores_onto_a_fully_started_clean_database():
    """RUNBOOK §5, путь «поднять пустую базу и один раз запустить приложение»:
    архив базы, прошедшей стартовые хуки веба, восстанавливается, повторный
    старт ничего не роняет, сессия читается тем же ключом."""
    async with _databases("r11_src", "r11_dst") as (src, dst):
        archive, acc_id = await _prod_like_backup(_dsn(src))
        payload = bk.encrypt_archive(archive)
        parts = bk.split_parts(payload, part_size=len(payload) // 3 + 1)
        assert len(parts) >= 2
        restored = bk.decrypt_archive(b"".join(parts))  # «склеить части по порядку»
        assert restored == archive

        pool = await _start(_dsn(dst), web=True)
        try:
            drill = await bk.restore_drill(pool, restored)
            assert not drill["mismatched"] and not drill["skipped"], drill
            report = await bk.restore_archive(pool, restored)
            assert "tg_accounts" in report["restored"] and not report["skipped"], report
        finally:
            await pool.close()

        pool = await _start(_dsn(dst), web=True)
        try:
            errors = await pool.fetchval(
                "SELECT count(*) FROM schema_migrations WHERE status <> 'ok'")
            assert errors == 0, "повторный старт на восстановленной базе дал миграции с ошибкой"
            row = await db.get_tg_account(pool, acc_id, OWNER)
            assert row is not None and tv.decrypt_token(row["session_str"]) == SESSION
        finally:
            await pool.close()
