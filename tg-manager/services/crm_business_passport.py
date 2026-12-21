"""Паспорт бизнеса за год — бизнес, готовый к продаже (план CRM, Б3).

Покупатель бизнеса или инвестор спрашивает одно и то же: сколько выручки по
месяцам, сколько покупателей, сколько из них возвращаются, какой средний
чек, не держится ли всё на одном товаре. Здесь эти цифры собраны из заказов
CRM за 12 месяцев, по главной валюте (той, в которой больше всего заказов).

Только факты из своих заказов, без прогнозов и оценки стоимости: оценку
делает человек. Без ИИ: только SQL и арифметика. Это черновик, владелец
сам решает, кому и что показывать.
"""
from __future__ import annotations

import io
import json
from collections import Counter
from typing import Optional

_ORDERS_SQL = """
SELECT o.customer_chat_id AS buyer, o.created_at, o.total_cents, o.currency, o.items
  FROM bot_sales_orders o
 WHERE o.owner_id = $1 AND o.status <> 'cancelled'
   AND o.created_at > NOW() - INTERVAL '12 months'
 ORDER BY o.created_at
"""

MIN_ORDERS = 5


def _money(cents: int) -> str:
    return f"{cents / 100:,.0f}".replace(",", " ")


def _items(items) -> list[dict]:
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except ValueError:
            return []
    return [it for it in (items or []) if isinstance(it, dict)]


def facts(rows: list[dict]) -> Optional[dict]:
    """Цифры паспорта по главной валюте. None — заказов слишком мало. ЧИСТАЯ."""
    if not rows:
        return None
    cur = Counter((r.get("currency") or "").upper() for r in rows).most_common(1)[0][0]
    rows = [r for r in rows if (r.get("currency") or "").upper() == cur]
    if len(rows) < MIN_ORDERS:
        return None
    by_month: dict[str, int] = {}
    per_buyer: Counter = Counter()
    goods: Counter = Counter()
    revenue = 0
    for r in rows:
        total = int(r.get("total_cents") or 0)
        revenue += total
        month = str(r.get("created_at"))[:7]
        by_month[month] = by_month.get(month, 0) + total
        per_buyer[r.get("buyer")] += 1
        for it in _items(r.get("items")):
            qty = int(it.get("qty") or 1)
            goods[it.get("name") or "товар"] += int(it.get("price_cents") or 0) * qty or qty
    buyers = len(per_buyer)
    repeat = sum(1 for n in per_buyer.values() if n >= 2)
    top = goods.most_common(1)
    top_share = round(100 * top[0][1] / sum(goods.values())) if top and sum(goods.values()) else None
    months = sorted(by_month)
    return {
        "currency": cur, "orders": len(rows), "revenue": revenue, "buyers": buyers,
        "repeat_share": round(100 * repeat / buyers) if buyers else 0,
        "avg_check": revenue // len(rows), "months": [(m, by_month[m]) for m in months],
        "top_item": top[0][0] if top else None, "top_share": top_share,
        "best_month": max(months, key=lambda m: by_month[m]) if months else None,
    }


def text(f: Optional[dict]) -> str:
    """Сообщение владельцу. ЧИСТАЯ."""
    if not f:
        return (f"📊 Для паспорта бизнеса пока мало заказов: нужно хотя бы {MIN_ORDERS} "
                "за последние 12 месяцев.")
    cur = f["currency"]
    lines = [
        f"📊 <b>Паспорт бизнеса за 12 месяцев</b> ({cur})",
        "",
        f"• Выручка: {_money(f['revenue'])} за {len(f['months'])} мес., заказов {f['orders']}",
        f"• Средний чек: {_money(f['avg_check'])}",
        f"• Покупателей: {f['buyers']}, вернулись за второй покупкой {f['repeat_share']}%",
    ]
    if f["best_month"]:
        best = dict(f["months"])[f["best_month"]]
        lines.append(f"• Лучший месяц: {f['best_month']} — {_money(best)}")
    if f["top_item"] and f["top_share"] is not None:
        import html
        warn = " — бизнес сильно зависит от одного товара" if f["top_share"] >= 50 else ""
        lines.append(f"• Главный товар: {html.escape(str(f['top_item']))}, {f['top_share']}% продаж{warn}")
    lines += ["", "Только факты из ваших заказов, без оценки стоимости. "
                  "Помесячная выручка — в файле. Кому показывать, решаете вы."]
    return "\n".join(lines)


def to_csv(f: dict) -> bytes:
    """Помесячная выручка для покупателя или инвестора. ЧИСТАЯ."""
    from services.security import safe_csv_writer

    buf = io.StringIO()
    w = safe_csv_writer(buf, delimiter=";")
    w.writerow(["Месяц", f"Выручка, {f['currency']}"])
    for m, cents in f["months"]:
        w.writerow([m, f"{cents / 100:.2f}"])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


async def build(pool, owner_id: int) -> Optional[dict]:
    return facts([dict(r) for r in await pool.fetch(_ORDERS_SQL, int(owner_id))])
