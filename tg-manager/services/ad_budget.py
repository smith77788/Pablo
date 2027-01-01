"""Жёсткий месячный лимит рекламы агента Infragram.

Владелец 01.01.2027: «Месячный лимит 50$». Любая платная реклама, которую
агент когда-либо запустит (рекламные кабинеты по официальным API), сначала
резервирует сумму здесь: `reserve` откажет, если резерв вместе с уже
потраченным в этом календарном месяце (по Киеву) превысит лимит. Лимит общий
на все рекламные каналы. Без лимита (PLATFORM_ADS_MONTHLY_CAP_USD не задан или
0) реклама выключена: `reserve` не даёт ни цента.

Сам модуль денег не тратит и к рекламным кабинетам не ходит: он только
решает, можно ли, и ведёт учёт. Кабинет и его пополнение — владельца.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

log = logging.getLogger(__name__)

ENV = "PLATFORM_ADS_MONTHLY_CAP_USD"


def monthly_cap() -> Decimal:
    """Лимит месяца в долларах; 0 — реклама выключена. Кривое значение = 0."""
    from config import env_text
    raw = env_text(ENV).strip().replace(",", ".")
    try:
        cap = Decimal(raw) if raw else Decimal(0)
    except Exception:
        log.warning("ad_budget: негодный %s=%r — реклама выключена", ENV, raw)
        return Decimal(0)
    return cap if cap > 0 else Decimal(0)


def month_of(now: datetime | None = None) -> date:
    """Календарный месяц по Киеву. ЧИСТАЯ."""
    from services.platform_agent import _local_tz
    local = (now or datetime.now(timezone.utc)).astimezone(_local_tz())
    return date(local.year, local.month, 1)


def allowed(cap: Decimal, used: Decimal, amount: Decimal) -> bool:
    """Влезает ли трата в лимит. ЧИСТАЯ."""
    return amount > 0 and cap > 0 and used + amount <= cap


def _money(v) -> Decimal:
    return Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def used(pool, month: date | None = None) -> Decimal:
    v = await pool.fetchval(
        "SELECT COALESCE(sum(amount_usd), 0) FROM platform_ad_spend "
        "WHERE month=$1 AND status IN ('reserved','confirmed')", month or month_of())
    return _money(v or 0)


async def reserve(pool, channel: str, amount_usd, note: str = "") -> int | None:
    """Занять сумму под трату. id резерва или None — лимит не даёт.

    Проверка и запись — в одной транзакции под замком месяца: две траты
    одновременно не проскочат лимит вдвоём."""
    amount = _money(amount_usd)
    cap = monthly_cap()
    month = month_of()
    async with pool.acquire() as con, con.transaction():
        await con.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                          f"platform_ad_spend:{month.isoformat()}")
        spent = _money(await con.fetchval(
            "SELECT COALESCE(sum(amount_usd), 0) FROM platform_ad_spend "
            "WHERE month=$1 AND status IN ('reserved','confirmed')", month) or 0)
        if not allowed(cap, spent, amount):
            log.info("ad_budget: отказ %s $ на %s: потрачено %s из %s", amount, channel, spent, cap)
            return None
        return await con.fetchval(
            "INSERT INTO platform_ad_spend(channel, amount_usd, note, month) "
            "VALUES($1,$2,$3,$4) RETURNING id", channel[:40], amount, note[:200], month)


async def confirm(pool, reservation_id: int) -> None:
    await pool.execute("UPDATE platform_ad_spend SET status='confirmed' WHERE id=$1 "
                       "AND status='reserved'", int(reservation_id))


async def release(pool, reservation_id: int) -> None:
    """Трата не случилась — вернуть сумму в лимит."""
    await pool.execute("UPDATE platform_ad_spend SET status='released' WHERE id=$1 "
                       "AND status='reserved'", int(reservation_id))


def report_line(cap: Decimal, spent: Decimal) -> str:
    """Строка отчёта агента. ЧИСТАЯ."""
    if cap <= 0:
        return "📣 Реклама выключена: месячный лимит не задан."
    return f"📣 Реклама в этом месяце: {spent} $ из {cap} $."
