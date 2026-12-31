"""Закупка под прогноз (план CRM, С8), первая версия без ИИ.

ЗАЧЕМ. Товар заканчивается внезапно: владелец видит это, когда клиент уже
спросил, а отвечать нечего. Если в каталоге бота-продавца указан остаток
(stock_qty), а товар продаётся, можно заранее сказать, на сколько дней его
хватит и сколько докупить на месяц. Раз в неделю сводка называет до трёх
таких товаров.

ПРАВИЛА.
* Скорость продаж — штуки в неотменённых заказах за 30 дней; товар заказа
  сопоставляется с каталогом по названию без учёта регистра.
* Остаток — то, что владелец указал в каталоге: CRM его не уменьшает сама,
  поэтому в строке прямо сказано «по остатку в каталоге».
* В сводку попадает товар, если за 30 дней продано не меньше MIN_SOLD штук
  и остатка хватит не больше чем на WARN_DAYS дней.
* Сколько докупить — на 30 дней вперёд при той же скорости, за вычетом
  остатка. Заказ поставщику оформляет владелец.
"""
from __future__ import annotations

import html
import logging
import math
from typing import Optional

log = logging.getLogger(__name__)

LOOKBACK_DAYS = 30
MIN_SOLD = 5
WARN_DAYS = 14
TOP = 3

_SQL = f"""
WITH s AS (
    SELECT LOWER(TRIM(COALESCE(it->>'product', it->>'name'))) AS n,
           SUM(CASE WHEN COALESCE(it->>'qty', '') ~ '^[0-9]{{1,6}}$'
                    THEN GREATEST((it->>'qty')::int, 1) ELSE 1 END) AS sold
      FROM bot_sales_orders o
      CROSS JOIN LATERAL jsonb_array_elements(
           CASE WHEN jsonb_typeof(o.items) = 'array' THEN o.items ELSE '[]'::jsonb END) it
     WHERE o.owner_id = $1 AND o.status <> 'cancelled'
       AND o.created_at > NOW() - INTERVAL '{LOOKBACK_DAYS} days'
       AND jsonb_typeof(it) = 'object' AND COALESCE(TRIM(it->>'name'), '') <> ''
     GROUP BY 1
)
SELECT MAX(p.name) AS name, SUM(p.stock_qty) AS stock, MAX(s.sold) AS sold
  FROM bot_sales_products p
  JOIN s ON s.n = LOWER(TRIM(p.name))
 WHERE p.owner_id = $1 AND p.is_active AND p.stock_qty IS NOT NULL
 GROUP BY LOWER(TRIM(p.name))
"""


def plan(rows: list[dict], top: Optional[int] = TOP) -> list[dict]:
    """Товары, которые скоро закончатся, по срочности. ЧИСТАЯ.

    top=None — все, сколько есть: в недельную сводку идут первые TOP, а на
    экране мини-аппа обрезать список незачем — владелец закупается по всему.
    """
    out = []
    for r in rows or []:
        sold, stock = int(r.get("sold") or 0), max(int(r.get("stock") or 0), 0)
        if sold < MIN_SOLD:
            continue
        per_day = sold / LOOKBACK_DAYS
        days = stock / per_day
        if days > WARN_DAYS:
            continue
        out.append({"name": str(r.get("name") or "товар"), "stock": stock, "per_week": round(per_day * 7),
                    "days": math.floor(days), "buy": max(math.ceil(per_day * 30) - stock, 0)})
    out.sort(key=lambda x: (x["days"], -x["per_week"]))
    return out if top is None else out[:int(top)]


def _item(x: dict) -> str:
    left = "уже нет" if x["stock"] == 0 else (
        f"осталось {x['stock']} шт., хватит " + ("меньше чем на день" if x["days"] < 1
                                                 else f"дней на {x['days']}"))
    return (f"«{html.escape(x['name'])}» — {left}, продаётся около {x['per_week']} шт. в неделю, "
            f"на месяц докупить ~{x['buy']}")


def line(items: list[dict]) -> Optional[str]:
    """Строка недельной сводки. ЧИСТАЯ."""
    if not items:
        return None
    return "📦 Скоро закончится (по остатку в каталоге): " + "; ".join(_item(x) for x in items) + "."


# Сколько товаров вообще с остатком: без этого молчание прогноза нельзя
# отличить от «всё хорошо». CRM остаток сама не уменьшает, и товар без
# stock_qty в прогноз не попадает НИКОГДА — об этом надо сказать прямо.
_TRACKED_SQL = """
SELECT COUNT(*) FILTER (WHERE stock_qty IS NOT NULL) AS tracked,
       COUNT(*) AS total
  FROM bot_sales_products
 WHERE owner_id = $1 AND is_active
"""


async def report(pool, owner_id: int) -> dict:
    """Весь прогноз закупки, не только тройка для сводки. Только чтение."""
    rows = [dict(r) for r in await pool.fetch(_SQL, int(owner_id))]
    counts = dict(await pool.fetchrow(_TRACKED_SQL, int(owner_id)) or {})
    tracked = int(counts.get("tracked") or 0)
    total = int(counts.get("total") or 0)
    return {
        "items": plan(rows, top=None),
        "tracked": tracked,
        "total": total,
        "untracked": max(total - tracked, 0),
        "lookback_days": LOOKBACK_DAYS,
        "min_sold": MIN_SOLD,
        "warn_days": WARN_DAYS,
    }


async def weekly_line(pool, owner_id: int) -> Optional[str]:
    rows = [dict(r) for r in await pool.fetch(_SQL, int(owner_id))]
    return line(plan(rows))
