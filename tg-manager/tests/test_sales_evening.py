"""Вечерний итог продавца (services/sales_evening): раз в день, по делу и отключаемо."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

import pytest

from services import sales_evening as ev

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWN = 990_747_001
EVENING = datetime(2099, 1, 5, 17, 30, tzinfo=timezone.utc)      # 20:30 по Москве


def _day(**kw):
    return {"sums": [], "waiting": 0, "talks": 0, "missing": [], "forgotten": 0, **kw}


def test_пустой_день_молчит():
    assert ev.text(_day()) == "" and ev.text(_day(forgotten=5)) == ""


def test_деньги_упущенное_и_чего_не_было():
    said = ev.text(_day(sums=[(150000, "RUB", 2), (2500, "USD", 1)], waiting=1, missing=[{"phrase": "<b>эклер", "people": 3}]))
    assert "3 заказа" in said and " и " in said and "подтверждения: 1" in said and "&lt;b&gt;эклер (3)" in said
    assert "заказов сегодня нет" in ev.text(_day(talks=4))


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_один_раз_в_день_и_тишина_по_кнопке(monkeypatch):
    from services import bot_api, sales_desk
    sent = []

    async def send(_http, _token, chat, text, **_kw):
        sent.append((chat, text))
        return True, None

    async def read(_pool, owner):
        return _day(talks=1 if owner == OWN else 0)
    monkeypatch.setattr(bot_api, "send_message", send)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "t")
    monkeypatch.setattr(ev, "read", read)

    async def go():
        import asyncpg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await pool.execute("DELETE FROM sales_evening")
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWN)
            await pool.execute("INSERT INTO bot_sales_personas(owner_id, name, is_active) VALUES($1,'Т',TRUE)", OWN)
            assert await ev.run_sweep(pool, None, EVENING.replace(hour=9)) == 0      # днём не пишем
            await asyncio.gather(ev.run_sweep(pool, None, EVENING), ev.run_sweep(pool, None, EVENING))
            assert [c for c, _t in sent] == [OWN]
            await ev.run_sweep(pool, None, EVENING.replace(day=6))
            assert len(sent) == 2
            await ev.mute(pool, OWN)
            await ev.run_sweep(pool, None, EVENING.replace(day=7))
            assert len(sent) == 2
        finally:
            await pool.execute("DELETE FROM sales_evening")
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWN)
            await pool.close()
    asyncio.run(go())


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_цифры_читаются_из_настоящих_таблиц():
    async def go():
        import asyncpg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            assert await ev.read(pool, OWN + 1) == _day()
        finally:
            await pool.close()
    asyncio.run(go())
