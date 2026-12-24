"""Нагрузка команды и расчёт по результату (план CRM, Р7 + Р3).

Р7 — подсказка о найме в недельной сводке. Если за неделю клиенты часто
ждали ответа дольше нормы (services/crm_reply_timer) и новых диалогов стало
заметно больше обычного, сводка говорит: похоже, людей не хватает. Решение
о найме — за владельцем.

Р3 — результат каждого человека команды за месяц в книге продаж: сколько
заказов и на какую сумму пришло из диалогов, которые он вёл. Это только
расчёт для оплаты по результату: Infragram ничего не платит и не считает
зарплату, правило оплаты выбирает владелец.

Без ИИ: только SQL и арифметика.
"""
from __future__ import annotations

import html
from typing import Optional

LATE_MIN = 5        # опозданий за неделю, чтобы вообще говорить о нагрузке
LATE_ALONE = 10     # столько опозданий — уже повод, даже без роста диалогов
GROWTH = 1.3        # новых диалогов на 30% больше обычного

_LOAD_SQL = """
SELECT
  (SELECT COUNT(*) FROM crm_reply_nudges
    WHERE owner_id = $1 AND sent_at > NOW() - INTERVAL '7 days') AS late,
  (SELECT COUNT(*) FROM bot_sales_dialogs
    WHERE owner_id = $1 AND created_at > NOW() - INTERVAL '7 days') AS new_week,
  (SELECT COUNT(*) FROM bot_sales_dialogs
    WHERE owner_id = $1 AND created_at <= NOW() - INTERVAL '7 days'
      AND created_at > NOW() - INTERVAL '35 days') AS new_prev4,
  (SELECT COUNT(*) FROM sales_team WHERE owner_id = $1) AS team
"""

_TEAM_SQL = """
SELECT t.user_id, COALESCE(NULLIF(t.name, ''), 'без имени') AS name, o.currency,
       COUNT(*) AS orders, SUM(o.total_cents) AS revenue
  FROM bot_sales_orders o
  JOIN bot_sales_dialogs d ON d.bot_id = o.bot_id AND d.customer_chat_id = o.customer_chat_id
  JOIN sales_team t ON t.owner_id = o.owner_id AND t.user_id = d.assigned_user_id
 WHERE o.owner_id = $1 AND o.status <> 'cancelled'
   AND o.created_at >= ($2::date)::timestamp AT TIME ZONE $4
   AND o.created_at <  ($3::date)::timestamp AT TIME ZONE $4
 GROUP BY t.user_id, t.name, o.currency
 ORDER BY SUM(o.total_cents) DESC
"""


def hint(m: dict) -> Optional[str]:
    """Строка сводки о нехватке людей. None — всё спокойно. ЧИСТАЯ."""
    late = int(m.get("late") or 0)
    week = int(m.get("new_week") or 0)
    usual = int(m.get("new_prev4") or 0) / 4
    grew = usual > 0 and week >= usual * GROWTH
    if late < LATE_MIN or not (grew or late >= LATE_ALONE):
        return None
    team = int(m.get("team") or 0)
    who = f"в команде {team} чел." if team else "отвечаете вы один"
    load = f" Новых диалогов {week}, обычно около {round(usual)}." if grew else ""
    return (f"👥 Похоже, людей не хватает: за неделю клиенты {late} раз ждали ответа дольше нормы."
            f"{load} Сейчас {who}. Если так пойдёт и дальше, стоит взять ещё одного человека на смену.")


async def load_line(pool, owner_id: int) -> Optional[str]:
    row = await pool.fetchrow(_LOAD_SQL, int(owner_id))
    return hint(dict(row)) if row else None


def _money(cents: int) -> str:
    return f"{cents / 100:,.2f}".replace(",", " ")


def team_text(rows: list[dict]) -> Optional[str]:
    """Блок «по команде» для книги продаж. None — команды или её заказов нет. ЧИСТАЯ."""
    if not rows:
        return None
    lines = [f"• {html.escape(str(r['name']))}: заказов {int(r['orders'])} на "
             f"{_money(int(r['revenue'] or 0))} {(r.get('currency') or '').upper()}".rstrip()
             for r in rows]
    return ("👥 <b>По команде</b> (заказы из диалогов, которые вёл человек)\n" + "\n".join(lines)
            + "\nЭто расчёт для оплаты по результату. Правило оплаты выбираете вы, "
              "Infragram ничего не начисляет и не платит.")


async def team_rows(pool, owner_id: int, first, nxt, tz: str) -> list[dict]:
    return [dict(r) for r in await pool.fetch(_TEAM_SQL, int(owner_id), first, nxt, tz)]
