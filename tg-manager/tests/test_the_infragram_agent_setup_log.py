"""Агент Infragram: причина незаконченной настройки понятна и не засоряет журнал.

Прод 01–02.01.2027: «platform_agent: настройка не закончена: канал
@Infragram_Info не подключён к Infragram у администратора» — каждые 10 минут,
около 144 строк в сутки, без имени администратора, у которого агент ищет канал,
и без проверки остальных администраторов из ADMIN_IDS.
"""
from __future__ import annotations

import asyncio
import logging

from services import platform_agent as pa


def _quiet(monkeypatch, problems):
    async def boot(_pool):
        return {"problems": list(problems)}

    async def nothing(*a, **k):
        return None
    monkeypatch.setenv("PLATFORM_AGENT", "on")
    monkeypatch.setattr(pa, "enabled", lambda: True)
    monkeypatch.setattr(pa, "bootstrap", boot)
    monkeypatch.setattr(pa, "_tell_problems", nothing)
    for name in ("followup_sweep", "maybe_report", "watchdog"):
        monkeypatch.setattr(pa, name, nothing)
    from services import platform_instagram, referral_offer
    monkeypatch.setattr(platform_instagram, "tick", nothing)
    monkeypatch.setattr(referral_offer, "run_once", nothing)


def test_same_problem_is_logged_once(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=pa.log.name)
    pa._LAST_PROBLEMS.clear()
    _quiet(monkeypatch, ["канал @x не подключён к Infragram у администратора 1"])
    for _ in range(3):
        asyncio.run(pa.tick(None, None))
    lines = [r for r in caplog.records if "настройка не закончена" in r.getMessage()]
    assert len(lines) == 1


def test_problem_names_who_has_the_channel(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "11,22")

    async def channel_of(_pool, owner, username):
        return {"channel_id": 5} if owner == 22 else None
    monkeypatch.setattr(pa, "_admin_channel", channel_of)
    text = asyncio.run(pa._channel_problem(None, 11, "Infragram_Info"))
    assert "администратора 22" in text and "агент работает от 11" in text

    monkeypatch.setenv("ADMIN_IDS", "11")
    text = asyncio.run(pa._channel_problem(None, 11, "Infragram_Info"))
    assert "у администратора 11" in text
