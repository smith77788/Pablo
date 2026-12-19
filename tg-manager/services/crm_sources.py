"""Откуда клиенты, сколько у каждого источника посетителей и заказчиков.

ЗАЧЕМ. Владелец раздаёт ссылки на бота с меткой (канал, реклама, визитка —
bot_deep_links), и бот считает переходы. Но переходы не платят: важно,
сколько людей с каждой ссылки сделали заказ и какова сумма этих заказов. Здесь это считается
и раз в неделю приходит строкой в сводке «Неделя в CRM».

ПРАВИЛА.
* Человек принадлежит ссылке, по которой пришёл впервые за WINDOW дней
  (первое касание), среди ботов владельца.
* Учитывается неотменённый заказ после перехода, не оплата. Суммы по валютам отдельно.
* Без ИИ, только SQL. Клиентам ничего не уходит.
"""
from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

SHOW = 4

_FIRST = """
SELECT DISTINCT ON (dv.user_id) dv.user_id, l.id AS link_id, l.name, dv.visited_at
  FROM deep_link_visits dv
  JOIN bot_deep_links l ON l.id = dv.link_id
  JOIN managed_bots b ON b.bot_id = l.bot_id
 WHERE b.added_by = $1 AND dv.visited_at > NOW() - INTERVAL '90 days'
 ORDER BY dv.user_id, dv.visited_at, l.id
"""

REPORT_SQL = """
WITH v AS (""" + _FIRST + """),
people AS (
    SELECT link_id, name, COUNT(*) AS people FROM v GROUP BY link_id, name
),
orders AS (
    SELECT v.link_id, o.customer_chat_id, o.currency, o.total_cents
    FROM v JOIN bot_sales_orders o
      ON o.owner_id = $1 AND o.customer_chat_id = v.user_id
     AND o.status <> 'cancelled' AND o.created_at >= v.visited_at
),
buyers AS (
    SELECT link_id, COUNT(DISTINCT customer_chat_id) AS buyers FROM orders GROUP BY link_id
),
money AS (
    SELECT link_id, currency, SUM(total_cents) AS cents FROM orders GROUP BY link_id, currency
)
SELECT p.link_id, p.name, p.people, COALESCE(b.buyers, 0) AS buyers, m.currency, m.cents
  FROM people p LEFT JOIN buyers b USING (link_id) LEFT JOIN money m USING (link_id)
"""


def summarize(rows: list[dict]) -> list[dict]:
    """One audience count per link; currency rows repeat those counts, not people."""
    by: dict[int, dict] = {}
    for r in rows:
        key = int(r["link_id"])
        item = by.setdefault(key, {
            "link_id": key, "name": str(r["name"] or "без названия"),
            "people": int(r["people"]), "buyers": int(r["buyers"]), "money": {},
        })
        if r.get("currency") and r.get("cents"):
            item["money"][str(r["currency"])] = int(r["cents"])
    return sorted(by.values(), key=lambda d: (-d["buyers"], -d["people"], d["link_id"]))


def line(items: list[dict]) -> str | None:
    """Строка сводки. ЧИСТАЯ."""
    if not items:
        return None
    from services.crm_promo import _money
    parts = []
    for d in items[:SHOW]:
        duplicate = any(other["link_id"] != d["link_id"] and other["name"] == d["name"] for other in items)
        label = html.escape(d["name"]) + (f" · ссылка {d['link_id']}" if duplicate else "")
        money = ", ".join(html.escape(_money(v, c)) for c, v in sorted(d["money"].items()))
        parts.append(f"«{label}» — {d['people']} чел., с заказом {d['buyers']}"
                     + (f" на {money}" if money else ""))
    return "🔗 Откуда клиенты за 90 дней: " + "; ".join(parts)


async def report(pool, owner_id: int) -> list[dict]:
    return summarize([dict(r) for r in await pool.fetch(REPORT_SQL, int(owner_id))])
