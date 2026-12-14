"""Автобэкап считает расписание от последнего успеха, а не от старта процесса.

Прод-лог 13.12.2026: ~20 деплоев за день, и каждый старт снимал полный дамп с
учением восстановления (~8 минут нагрузки на базу). «Каждые 6ч» на деле было
«каждые 30 минут». А упавший по таймауту бэкап ждал следующей попытки 6 часов.
"""
import asyncio

import pytest

from services import db_backup as bk


class _Stop(Exception):
    pass


class _Pool:
    def __init__(self, age):
        self.age = age
        self.marked = 0

    async def fetchval(self, sql, *args):
        assert "platform_settings" in sql
        return self.age

    async def execute(self, sql, *args):
        assert "platform_settings" in sql and args == ("db_backup_last_ok",)
        self.marked += 1


def _drive(monkeypatch, pool, results, n_sleeps):
    monkeypatch.setenv("DB_BACKUP_ENABLED", "1")
    monkeypatch.setattr(bk, "backup_chat_id", lambda: 1)
    monkeypatch.setattr(bk, "_INTERVAL_SEC", 6 * 3600)
    monkeypatch.setattr(bk, "_RETRY_SEC", 1800)
    sleeps, runs = [], []
    real_sleep = asyncio.sleep

    async def _sleep(sec):
        sleeps.append(sec)
        if len(sleeps) >= n_sleeps:
            raise _Stop
        await real_sleep(0)

    async def _once(pool_, bot, **kw):
        runs.append(kw)
        return results.pop(0)

    monkeypatch.setattr(bk.asyncio, "sleep", _sleep)
    monkeypatch.setattr(bk, "run_backup_once", _once)
    loop = asyncio.new_event_loop()
    try:
        with pytest.raises(_Stop):
            loop.run_until_complete(bk.run_backup_loop(pool, object()))
    finally:
        loop.close()
    return sleeps, runs


def test_a_fresh_backup_is_not_repeated_on_restart(monkeypatch):
    pool = _Pool(age=3600.0)  # час назад
    sleeps, runs = _drive(monkeypatch, pool, [], n_sleeps=2)
    assert sleeps == [120, 5 * 3600]
    assert runs == []


def test_no_mark_means_backup_now_and_mark_on_success(monkeypatch):
    pool = _Pool(age=None)
    sleeps, runs = _drive(monkeypatch, pool, [{"ok": True}], n_sleeps=2)
    assert sleeps == [120, 6 * 3600]
    assert len(runs) == 1 and pool.marked == 1


def test_a_failed_backup_retries_in_half_an_hour(monkeypatch):
    pool = _Pool(age=7 * 3600.0)
    sleeps, runs = _drive(monkeypatch, pool, [{"ok": False, "error": "дамп"}], n_sleeps=2)
    assert sleeps == [120, 1800]
    assert pool.marked == 0
