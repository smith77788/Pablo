"""Здоровье экосистемы считается на numeric-колонках, а не обрывается.

`account_health_history.health_score` — numeric, asyncpg отдаёт его как
Decimal, и `Decimal * float` бросает TypeError. На проде (13.12.2026) лог
показывал «compute_health eco=2 прерван: unsupported operand type(s) for *:
'decimal.Decimal' and 'float'»: расчёт обрывался на первом же шаге, и
стабильность, надёжность, восстановление оставались на умолчаниях.
Заглушка в соседнем наборе отдаёт пустые строки, поэтому этого не видела.
"""
import asyncio
from decimal import Decimal


class _Pool:
    async def fetch(self, sql, *args):
        if "account_health_history" in sql:
            return [{"trust_score": Decimal("0.80"), "is_active": True,
                     "cooldown_until": None, "flood_count_7d": 0,
                     "h_score": Decimal("0.60")}]
        if "infra_memory_accounts" in sql:
            return [{"success_rate": Decimal("0.90")}]
        return []

    async def fetchrow(self, sql, *args):
        return {"done": 7, "total": 10}

    async def fetchval(self, sql, *args):
        return 0


def test_decimal_rows_do_not_interrupt_the_computation():
    from services import ecosystem_brain as eb

    loop = asyncio.new_event_loop()
    try:
        h = loop.run_until_complete(eb.compute_health(_Pool(), 2, 22))
    finally:
        loop.close()
    assert h.partial is False
    # 0.8*0.4 + 0.6*0.35 + 1.0*0.25 — измерено, а не умолчание 1.0
    assert h.health_score == 0.78
    assert h.reliability_score == 0.9
