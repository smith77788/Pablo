"""Маршрутизация по таланту (план CRM, пункт 9), первая версия без ИИ.

ЗАЧЕМ. В команде обычно есть человек, у которого клиенты заказывают
заметно чаще. Если владелец этого не видит, сложные и дорогие клиенты
достаются тому, кто первым взял диалог. Раз в неделю сводка называет
такого человека, когда разница устойчивая, и подсказывает, как этим
воспользоваться. Кому отдавать диалоги, решает владелец: здесь ничего
не переназначается само.

ПРАВИЛА.
* Диалоги бота-продавца за 90 дней, которые взял человек (assigned_user_id).
* Диалог «с заказом», если после его начала тот же клиент сделал
  неотменённый заказ через того же бота.
* Говорим только при 2+ людях с MIN_DIALOGS диалогами у каждого, если у
  лучшего доля заказов хотя бы в 1,5 раза и на 10 пунктов выше, чем у
  остальных вместе.
* Только SQL и арифметика.
"""
from __future__ import annotations

import html
import logging
from typing import Optional

log = logging.getLogger(__name__)

LOOKBACK_DAYS = 90
MIN_DIALOGS = 10
RATIO = 1.5
GAP = 10  # процентных пунктов

_SQL = f"""
SELECT d.assigned_user_id AS user_id,
       CASE WHEN d.assigned_user_id = $1 THEN 'вы'
            ELSE COALESCE(NULLIF(MAX(t.name), ''), 'без имени') END AS name,
       COUNT(*) AS dialogs,
       COUNT(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM bot_sales_orders o
            WHERE o.owner_id = $1 AND o.bot_id = d.bot_id
              AND o.customer_chat_id = d.customer_chat_id
              AND o.status <> 'cancelled' AND o.created_at >= d.created_at)) AS won
  FROM bot_sales_dialogs d
  LEFT JOIN sales_team t ON t.owner_id = $1 AND t.user_id = d.assigned_user_id
 WHERE d.owner_id = $1 AND d.assigned_user_id IS NOT NULL
   AND d.created_at > NOW() - INTERVAL '{LOOKBACK_DAYS} days'
   AND (d.assigned_user_id = $1 OR t.user_id IS NOT NULL)
 GROUP BY d.assigned_user_id
"""


def _pct(won: int, n: int) -> int:
    return round(won * 100 / n) if n else 0


def best(rows: list[dict]) -> Optional[dict]:
    """Лучший по доле диалогов с заказом, если разница устойчивая. ЧИСТАЯ."""
    people = [r for r in rows or [] if int(r.get("dialogs") or 0) >= MIN_DIALOGS]
    if len(people) < 2:
        return None
    top = max(people, key=lambda r: (int(r["won"]) / int(r["dialogs"]), int(r["dialogs"])))
    rest = [r for r in people if r is not top]
    rest_n = sum(int(r["dialogs"]) for r in rest)
    rest_won = sum(int(r["won"]) for r in rest)
    top_pct, rest_pct = _pct(int(top["won"]), int(top["dialogs"])), _pct(rest_won, rest_n)
    if top_pct - rest_pct < GAP or top_pct < rest_pct * RATIO:
        return None
    return {"name": top.get("name") or "без имени", "won": int(top["won"]),
            "dialogs": int(top["dialogs"]), "pct": top_pct, "rest_pct": rest_pct}


def line(b: Optional[dict]) -> Optional[str]:
    """Строка недельной сводки. ЧИСТАЯ."""
    if not b:
        return None
    who = html.escape(b["name"])
    return (f"🎯 Чаще всех до заказа доводит {who}: {b['won']} из {b['dialogs']} диалогов "
            f"({b['pct']}%), у остальных {b['rest_pct']}%. Можно отдавать этому человеку "
            "дорогих и сомневающихся клиентов, а остальным — разобрать пару его диалогов.")


async def weekly_line(pool, owner_id: int) -> Optional[str]:
    rows = [dict(r) for r in await pool.fetch(_SQL, int(owner_id))]
    return line(best(rows))
