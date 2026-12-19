"""Акция недели: одна идея по данным магазина, без ИИ.

ЗАЧЕМ. Владелец малого магазина редко садится придумывать акцию, а деньги
лежат на складе в товаре, который месяц никто не покупает. Раз в неделю,
в сводке «Неделя в CRM», CRM называет один повод: товар, который залежался
(больше всего денег на складе), или набор из хита и связанного с ним
товара. Решает и публикует владелец.

ПРАВИЛА.
* Только каталог и заказы бота-продавца самого владельца, без ИИ.
* «Залежался» — в наличии от MIN_STOCK шт., в каталоге дольше STALE_DAYS
  дней и ни одной продажи за STALE_DAYS дней, при том что магазин в это
  время продавал. Тихий магазин — не повод для скидки.
* Набор — хит (от HIT_QTY продаж за STALE_DAYS дней) и связанный товар из
  его связок (related_skus), который продаётся хуже.
* Клиентам отсюда не уходит ничего: строка в сводке владельцу.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

log = logging.getLogger(__name__)

STALE_DAYS = 30
MIN_STOCK = 3
HIT_QTY = 3

_SALES_SQL = """
SELECT LOWER(TRIM(it->>'name')) AS name,
       SUM(CASE WHEN (it->>'qty') ~ '^[0-9]{1,6}$' THEN (it->>'qty')::int ELSE 1 END) AS qty
  FROM bot_sales_orders o, jsonb_array_elements(
       CASE WHEN jsonb_typeof(o.items) = 'array' THEN o.items ELSE '[]'::jsonb END) it
 WHERE o.owner_id = $1 AND o.status <> 'cancelled'
   AND o.created_at > NOW() - INTERVAL '30 days'
 GROUP BY 1
"""

_PRODUCTS_SQL = """
SELECT name, sku, price_cents, currency, stock_qty, related_skus, created_at
  FROM bot_sales_products
 WHERE owner_id = $1 AND is_active AND in_stock AND (stock_qty IS NULL OR stock_qty > 0)
 ORDER BY id LIMIT 500
"""


def _utc(at) -> Optional[datetime]:
    if at is None:
        return None
    if isinstance(at, str):
        at = datetime.fromisoformat(at.replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def pick(products: list[dict], sales: dict, now: datetime) -> Optional[dict]:
    """Один повод для акции или None. ЧИСТАЯ.

    sales — {название в нижнем регистре: штук за 30 дней}."""
    if not sales:
        return None
    sold = lambda p: int(sales.get(str(p.get("name") or "").strip().lower(), 0))  # noqa: E731
    old = now - timedelta(days=STALE_DAYS)
    stale = [p for p in products
             if (p.get("stock_qty") or 0) >= MIN_STOCK and sold(p) == 0
             and (_utc(p.get("created_at")) or now) < old]
    if stale:
        p = max(stale, key=lambda x: int(x["stock_qty"]) * int(x.get("price_cents") or 0))
        hit = max(products, key=sold)
        return {"kind": "stale", "product": p, "hit": hit if sold(hit) >= HIT_QTY else None}
    by_sku = {str(p.get("sku") or "").strip(): p for p in products if str(p.get("sku") or "").strip()}
    for hit in sorted(products, key=sold, reverse=True):
        if sold(hit) < HIT_QTY:
            break
        for sku in str(hit.get("related_skus") or "").split(","):
            mate = by_sku.get(sku.strip())
            if mate and mate is not hit and sold(mate) < sold(hit):
                return {"kind": "bundle", "product": mate, "hit": hit}
    return None


def _money(cents: int, currency: str) -> str:
    v = cents / 100
    return (f"{v:,.0f}" if v == int(v) else f"{v:,.2f}").replace(",", " ") + f" {currency}"


def line(idea: Optional[dict]) -> Optional[str]:
    """Строка сводки. ЧИСТАЯ."""
    if not idea:
        return None
    p, hit = idea["product"], idea.get("hit")
    name = html.escape(str(p.get("name") or ""))
    if idea["kind"] == "stale":
        qty = int(p.get("stock_qty") or 0)
        tied = _money(qty * int(p.get("price_cents") or 0), str(p.get("currency") or ""))
        text = (f"📣 Идея акции: «{name}» больше {STALE_DAYS} дней без продаж, "
                f"на складе {qty} шт. (≈ {tied}).")
        if hit:
            text += f" Предложите его в наборе с хитом «{html.escape(str(hit.get('name') or ''))}» или со скидкой."
        else:
            text += " Предложите его со скидкой или в наборе."
        return text
    return (f"📣 Идея акции: набор «{html.escape(str(hit.get('name') or ''))}» + «{name}» — "
            "хит продаётся, а связанный товар отстаёт.")


async def idea(pool, owner_id: int, now: Optional[datetime] = None) -> Optional[dict]:
    now = now or datetime.now(timezone.utc)
    sales = {str(r["name"]): int(r["qty"] or 0) for r in await pool.fetch(_SALES_SQL, int(owner_id)) if r["name"]}
    if not sales:
        return None
    products = [dict(r) for r in await pool.fetch(_PRODUCTS_SQL, int(owner_id))]
    return pick(products, sales, now)
