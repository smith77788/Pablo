"""Откуда клиенты и сколько денег приносит каждый источник.

ЗАЧЕМ. Владелец раздаёт ссылки на бота с меткой (канал, реклама, визитка —
bot_deep_links), и бот считает переходы. Но переходы не платят: важно,
сколько людей с каждой ссылки купили и на какую сумму. Здесь это считается
и раз в неделю приходит строкой в сводке «Неделя в CRM».

ПРАВИЛА.
* Человек принадлежит ссылке, по которой пришёл впервые за WINDOW дней
  (первое касание), среди ботов владельца.
* Покупка — заказ бота-продавца (не отменённый) после перехода.
* Без ИИ, только SQL. Клиентам ничего не уходит.
"""
from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

SHOW = 4

_FIRST = """
SELECT DISTINCT ON (dv.user_id) dv.user_id, l.name, dv.visited_at
  FROM deep_link_visits dv
  JOIN bot_deep_links l ON l.id = dv.link_id
  JOIN managed_bots b ON b.bot_id = l.bot_id
 WHERE b.added_by = $1 AND dv.visited_at > NOW() - INTERVAL '90 days'
 ORDER BY dv.user_id, dv.visited_at
"""

REPORT_SQL = (
    "WITH v AS (" + _FIRST + ") "
    "SELECT v.name, COUNT(DISTINCT v.user_id) AS people, "
    "COUNT(DISTINCT o.customer_chat_id) AS buyers, o.currency, "
    "COALESCE(SUM(o.total_cents), 0) AS cents "
    "FROM v LEFT JOIN bot_sales_orders o ON o.owner_id = $1 AND o.customer_chat_id = v.user_id "
    "AND o.status <> 'cancelled' AND o.created_at >= v.visited_at "
    "GROUP BY v.name, o.currency")


def summarize(rows: list[dict]) -> list[dict]:
    """[{name, people, buyers, money: {валюта: копейки}}], богатые сверху. ЧИСТАЯ.

    Строки приходят по (ссылка, валюта): люди без покупок — с валютой NULL."""
    by: dict[str, dict] = {}
    for r in rows:
        name = str(r.get("name") or "без названия")
        d = by.setdefault(name, {"name": name, "people": 0, "buyers": 0, "money": {}})
        # Человек без заказов — в строке с валютой NULL, с заказами — в строке
        # своей валюты: строки не пересекаются, людей можно складывать.
        d["people"] += int(r.get("people") or 0)
        d["buyers"] += int(r.get("buyers") or 0)
        if r.get("currency") and int(r.get("cents") or 0):
            d["money"][str(r["currency"])] = d["money"].get(str(r["currency"]), 0) + int(r["cents"])
    return sorted(by.values(), key=lambda d: (sum(d["money"].values()), d["buyers"], d["people"]),
                  reverse=True)


def line(items: list[dict]) -> str | None:
    """Строка сводки. ЧИСТАЯ."""
    if not items:
        return None
    from services.crm_promo import _money
    parts = []
    for d in items[:SHOW]:
        money = ", ".join(_money(v, c) for c, v in sorted(d["money"].items()))
        parts.append(f"«{html.escape(d['name'])}» — {d['people']} чел., купили {d['buyers']}"
                     + (f" на {money}" if money else ""))
    return "🔗 Откуда клиенты за 90 дней: " + "; ".join(parts)


async def report(pool, owner_id: int) -> list[dict]:
    return summarize([dict(r) for r in await pool.fetch(REPORT_SQL, int(owner_id))])
