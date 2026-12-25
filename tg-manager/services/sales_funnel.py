"""Воронка менеджера продаж: диалог → заказ → оплата, по дням и по людям.

Сводка в «Статистике» менеджера (services/bot_sales_persona.persona_stats)
показывает итог за всё время. Здесь — как он менялся: сколько новых диалогов
было в каждый из последних дней, сколько из них дошло до подтверждённого
заказа и до оплаты; и сколько диалогов и заказов вёл каждый человек из
команды продаж (sales_team), кому передавали клиента.

Всё строго по owner_id и persona_id. Сбой чтения — пустой ответ, экран
статистики показывает остальное.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

DAYS = 14
from services.order_status import PAID as _DONE  # одна дверь набора
# (services/order_status.py), а не свой кортеж в каждом модуле.


def shape_days(rows: list[dict]) -> list[dict]:
    """Строки запроса → [{day: 'ДД.ММ', dialogs, orders, paid}], старые первыми. ЧИСТАЯ."""
    out = []
    for r in rows:
        d = r.get("day")
        out.append({"day": d.strftime("%d.%m") if hasattr(d, "strftime") else str(d or ""),
                    "dialogs": int(r.get("dialogs") or 0),
                    "orders": int(r.get("orders") or 0),
                    "paid": int(r.get("paid") or 0)})
    return out


def shape_people(rows: list[dict]) -> list[dict]:
    """[{name, dialogs, orders}] с именем человека или его id. ЧИСТАЯ."""
    return [{"name": (r.get("name") or "").strip() or f"ID {int(r.get('user_id') or 0)}",
             "dialogs": int(r.get("dialogs") or 0), "orders": int(r.get("orders") or 0)}
            for r in rows]


async def funnel(pool, persona_id: int, owner_id: int, days: int = DAYS) -> dict:
    """{days: [...], people: [...], paid: n} за последние `days` дней."""
    days = max(1, min(int(days), 60))
    try:
        day_rows = await pool.fetch(
            """WITH g AS (
                 SELECT generate_series(current_date - ($3::int - 1), current_date,
                                        interval '1 day')::date AS day)
               SELECT g.day,
                 (SELECT count(*) FROM bot_sales_dialogs d WHERE d.persona_id=$1
                    AND d.owner_id=$2 AND d.created_at::date = g.day) AS dialogs,
                 (SELECT count(*) FROM bot_sales_orders o WHERE o.persona_id=$1
                    AND o.owner_id=$2 AND o.status = ANY($4::text[])
                    AND o.created_at::date = g.day) AS orders,
                 (SELECT count(*) FROM bot_sales_orders o WHERE o.persona_id=$1
                    AND o.owner_id=$2 AND o.paid_at::date = g.day) AS paid
               FROM g ORDER BY g.day""",
            int(persona_id), int(owner_id), days, list(_DONE))
        people_rows = await pool.fetch(
            """SELECT d.assigned_user_id AS user_id, max(t.name) AS name,
                      count(DISTINCT d.id) AS dialogs, count(DISTINCT o.id) AS orders
               FROM bot_sales_dialogs d
               LEFT JOIN sales_team t ON t.owner_id = d.owner_id AND t.user_id = d.assigned_user_id
               LEFT JOIN bot_sales_orders o ON o.bot_id = d.bot_id
                    AND o.customer_chat_id = d.customer_chat_id AND o.owner_id = d.owner_id
                    AND o.status = ANY($4::text[])
                    AND o.created_at > now() - make_interval(days => $3)
               WHERE d.persona_id=$1 AND d.owner_id=$2 AND d.assigned_user_id IS NOT NULL
                 AND d.last_at > now() - make_interval(days => $3)
               GROUP BY d.assigned_user_id ORDER BY 4 DESC, 3 DESC LIMIT 10""",
            int(persona_id), int(owner_id), days, list(_DONE))
    except Exception:
        log.warning("sales_funnel: воронка не прочиталась persona=%s", persona_id, exc_info=True)
        return {"days": [], "people": [], "paid": 0}
    shaped = shape_days([dict(r) for r in day_rows])
    return {"days": shaped, "people": shape_people([dict(r) for r in people_rows]),
            "paid": sum(d["paid"] for d in shaped)}
