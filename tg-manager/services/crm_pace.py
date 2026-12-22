"""Темп месяца против прошлого (Э1, «цель против факта»), без ИИ.

Цель по умолчанию — не отстать от прошлого месяца: выручка с начала месяца
сравнивается с теми же днями прошлого месяца и даётся оценка на весь месяц
при нынешнем темпе. Только SQL и арифметика; строка уходит в недельную
сводку (services/crm_weekly). Выручка — заказы без отмены, как в книге
продаж (services/crm_sales_book).

Точность прогноза: с 14-го числа первая оценка месяца запоминается
(crm_pace_snaps), а в первые 10 дней следующего месяца сводка говорит,
насколько она сбылась. Так владелец видит, можно ли верить строке темпа.
"""
from __future__ import annotations

import calendar
import logging
from typing import Optional

log = logging.getLogger(__name__)

# Первые дни месяца — слишком мало данных для темпа.
MIN_DAY = 4
# С какого числа запоминаем оценку на месяц и до какого показываем, сбылась ли она.
SNAP_DAY = 14
CHECK_TO_DAY = 10

_SNAP_SQL = """
INSERT INTO crm_pace_snaps (owner_id, month, currency, estimate, made_day)
VALUES ($1, make_date($2, $3, 1), $4, $5, $6)
ON CONFLICT (owner_id, month, currency) DO NOTHING
"""

_PREV_SNAP_SQL = """
SELECT currency, estimate FROM crm_pace_snaps
 WHERE owner_id = $1 AND month = (make_date($2, $3, 1) - INTERVAL '1 month')::date
"""

_SQL = """
WITH b AS (
    SELECT date_trunc('month', NOW() AT TIME ZONE $2) AS m0,
           NOW() AT TIME ZONE $2 AS now_l
), o AS (
    SELECT o.currency, o.total_cents, o.created_at AT TIME ZONE $2 AS t
      FROM bot_sales_orders o
     WHERE o.owner_id = $1
       AND o.status <> 'cancelled'
       AND o.total_cents > 0
       AND o.created_at > NOW() - INTERVAL '70 days'
)
SELECT UPPER(COALESCE(o.currency, '')) AS currency,
       COALESCE(SUM(o.total_cents) FILTER (WHERE o.t >= b.m0), 0) AS now_c,
       COALESCE(SUM(o.total_cents) FILTER (
           WHERE o.t >= b.m0 - INTERVAL '1 month'
             AND o.t < LEAST(b.m0 - INTERVAL '1 month' + (b.now_l - b.m0), b.m0)), 0) AS prev_same,
       COALESCE(SUM(o.total_cents) FILTER (
           WHERE o.t >= b.m0 - INTERVAL '1 month' AND o.t < b.m0), 0) AS prev_full,
       MAX(EXTRACT(DAY FROM b.now_l))::int AS day,
       MAX(EXTRACT(YEAR FROM b.now_l))::int AS year,
       MAX(EXTRACT(MONTH FROM b.now_l))::int AS month
  FROM o, b
 GROUP BY 1
"""


def _money(cents: int) -> str:
    return f"{round(cents / 100):,}".replace(",", " ")


def pick(rows: list[dict]) -> Optional[dict]:
    """Главная валюта — где больше выручки за оба месяца. ЧИСТАЯ."""
    rows = [r for r in rows if (r.get("now_c") or 0) or (r.get("prev_full") or 0)]
    if not rows:
        return None
    return max(rows, key=lambda r: int(r.get("now_c") or 0) + int(r.get("prev_full") or 0))


def pace(row: dict) -> Optional[dict]:
    """Темп месяца. None — рано или не с чем сравнить. ЧИСТАЯ."""
    day, year, month = int(row.get("day") or 0), int(row.get("year") or 0), int(row.get("month") or 0)
    if day < MIN_DAY or not year or not month:
        return None
    now_c, same, full = int(row.get("now_c") or 0), int(row.get("prev_same") or 0), int(row.get("prev_full") or 0)
    if not same or not full:
        return None
    days = calendar.monthrange(year, month)[1]
    return {"currency": row.get("currency") or "", "now": now_c, "same": same, "full": full,
            "pct": round((now_c - same) * 100 / same), "estimate": round(now_c * days / day)}


def line(p: Optional[dict]) -> Optional[str]:
    """Строка для недельной сводки. ЧИСТАЯ."""
    if not p:
        return None
    cur = f" {p['currency']}" if p.get("currency") else ""
    pct = p["pct"]
    vs = f"{pct:+}%" if pct else "столько же"
    text = (f"📈 Месяц: {_money(p['now'])}{cur}, за те же дни прошлого — {_money(p['same'])} ({vs}). "
            f"При этом темпе выйдет около {_money(p['estimate'])} против {_money(p['full'])} за прошлый месяц")
    if pct <= -15:
        text += ". Отстаём: посмотрите остывающие сделки и поводы написать в утреннем плане"
    return text + "."


def check_line(snaps: list[dict], rows: list[dict], day: int) -> Optional[str]:
    """Сбылся ли прогноз на прошлый месяц (точность прогноза). ЧИСТАЯ.

    snaps — оценки прошлого месяца по валютам, rows — строки _SQL с фактом
    прошлого месяца (prev_full). Показываем в первые CHECK_TO_DAY дней."""
    if not snaps or day > CHECK_TO_DAY:
        return None
    fact = {str(r.get("currency") or ""): int(r.get("prev_full") or 0) for r in rows or []}
    best = max(snaps, key=lambda s: int(s.get("estimate") or 0))
    cur = str(best.get("currency") or "")
    est, got = int(best.get("estimate") or 0), fact.get(cur, 0)
    if est <= 0 or got <= 0:
        return None
    acc = max(0, round(100 - abs(got - est) * 100 / got))
    c = f" {cur}" if cur else ""
    return (f"🎯 Прогноз на прошлый месяц был около {_money(est)}{c}, вышло {_money(got)}{c}: "
            f"точность {acc}%.")


async def weekly_line(pool, owner_id: int) -> Optional[str]:
    from services.crm_promises import owner_tz

    tz = await owner_tz(pool, owner_id)
    rows = [dict(r) for r in await pool.fetch(_SQL, int(owner_id), getattr(tz, "key", None) or str(tz))]
    top = pick(rows) or {}
    p = pace(top)
    out = [line(p)]
    year, month, day = int(top.get("year") or 0), int(top.get("month") or 0), int(top.get("day") or 0)
    if year and month:
        try:
            if p and day >= SNAP_DAY:
                await pool.execute(_SNAP_SQL, int(owner_id), year, month, p["currency"], p["estimate"], day)
            snaps = [dict(r) for r in await pool.fetch(_PREV_SNAP_SQL, int(owner_id), year, month)]
            out.insert(0, check_line(snaps, rows, day))
        except Exception:
            log.debug("crm_pace: прогноз месяца не сохранён owner=%s", owner_id, exc_info=True)
    text = "\n".join(x for x in out if x)
    return text or None
