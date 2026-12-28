"""Устаревшая контрольная запись хранилища на НАСТОЯЩЕМ Postgres.

Юнит-тесты в test_vault_key_canary.py проверяют решение «запись устарела или
ключ сменился» на заглушке. Здесь — то, чего заглушка не видит: что запросы к
information_schema и выборка `LIKE 'ENC:%' LIMIT $1` принимаются Postgres, что
отсутствующая колонка не роняет проверку и что условная перезапись
(`WHERE canary=$2`) действительно меняет строку.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py; переменная та
же, INFRAGRAM_TEST_DSN. Тест заводит себе отдельную базу и удаляет её.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN (см. docstring)")


def _with_db_name(dsn: str, name: str) -> str:
    head, sep, query = dsn.partition("?")
    base = head.rsplit("/", 1)[0]
    return f"{base}/{name}{sep}{query}"


async def _scenario(monkeypatch):
    import asyncpg

    from database import db
    from services import token_vault

    name = "vault_canary_" + uuid.uuid4().hex[:10]
    try:
        admin = await asyncpg.connect(DSN)
    except Exception as exc:  # pragma: no cover — среда без базы
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    await admin.execute(f'CREATE DATABASE "{name}"')
    try:
        conn = await asyncpg.connect(_with_db_name(DSN, name))
        try:
            await conn.execute(
                "CREATE TABLE vault_key_check (id INT PRIMARY KEY, canary TEXT NOT NULL);"
                "CREATE TABLE tg_accounts (id SERIAL PRIMARY KEY, session_str TEXT NOT NULL);"
                # Колонки proxy в booster_sessions нет: старая схема.
                "CREATE TABLE booster_sessions (id SERIAL PRIMARY KEY, session_str TEXT NOT NULL);"
                "CREATE TABLE user_proxies (id SERIAL PRIMARY KEY, proxy_url TEXT NOT NULL);")

            monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "ключ-сентября")
            stale = token_vault.encrypt_token(db._VAULT_CANARY_PLAIN)
            await conn.execute("INSERT INTO vault_key_check VALUES (1, $1)", stale)

            monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "ключ-текущий")
            await conn.execute(
                "INSERT INTO tg_accounts(session_str) VALUES ($1), ($2), ('legacy-plain')",
                token_vault.encrypt_token("s1"), token_vault.encrypt_token("s2"))
            await conn.execute("INSERT INTO user_proxies(proxy_url) VALUES ($1)",
                               token_vault.encrypt_token("socks5://h:1"))

            assert await db.verify_vault_key(conn, strict=True) == "repaired"
            stored = await conn.fetchval("SELECT canary FROM vault_key_check WHERE id=1")
            assert stored != stale
            assert token_vault.try_decrypt(stored) == db._VAULT_CANARY_PLAIN
            assert await db.verify_vault_key(conn, strict=True) == "ok"

            # Теперь в базе есть секрет, который текущий ключ не открывает:
            # запись не трогаем, тревога остаётся.
            await conn.execute("UPDATE vault_key_check SET canary=$1 WHERE id=1", stale)
            monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "ключ-сентября")
            await conn.execute("INSERT INTO user_proxies(proxy_url) VALUES ($1)",
                               token_vault.encrypt_token("socks5://old:1"))
            monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "ключ-текущий")
            assert await db.verify_vault_key(conn) == "changed"
            assert await conn.fetchval("SELECT canary FROM vault_key_check WHERE id=1") == stale
        finally:
            await conn.close()
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()


def test_stale_canary_repair_on_real_postgres(monkeypatch):
    asyncio.run(_scenario(monkeypatch))
