"""Итоги ответов менеджера на аккаунтах попадают в «Фоновую работу» (S1, A3).

Счётчики account_sales_outcomes по дню разворачиваются в BACKGROUND_SQL в
отдельные ходы: удачные — ok, несостоявшиеся — failed, причина — последняя
записанная. Чужие строки и строки за пределами периода не считаются.
"""
import asyncpg
import pytest

from services import operation_health as H
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_outcomes_unfold_into_the_background_block(migrated_local_dsn):
    owner, other = 993421, 993422
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        rows = [(owner, 5, "ok", "ok", 4, None, 0),
                (owner, 5, "error", "deferred", 2, "Потолок 40 ответов в час — клиенту не ответили", 0),
                (owner, 6, "error", "error", 1, "Аккаунт не подключён к приёму сообщений", 0),
                (owner, 5, "error", "flood_wait", 9, "старое", 40),
                (other, 7, "error", "error", 3, "чужое", 0)]
        for o, acc, st, code, n, why, ago in rows:
            await pool.execute(
                "INSERT INTO account_sales_outcomes(owner_id, account_id, day, status, code, n, "
                "last_reason) VALUES($1, $2, CURRENT_DATE - $7::int, $3, $4, $5, $6)",
                o, acc, st, code, n, why, ago)
        got = {r["engine"]: r for r in await pool.fetch(H.BACKGROUND_SQL, owner, 7)}
        sales = got["account_sales"]
        assert (sales["ok"], sales["failed"]) == (4, 3)
        assert sales["error"] == "Потолок 40 ответов в час — клиенту не ответили"
        (row,) = [b for b in H.background([dict(r) for r in got.values()])
                  if b["engine"] == "account_sales"]
        assert row["label"] == "Менеджер продаж на аккаунтах"
