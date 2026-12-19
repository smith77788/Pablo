"""Проверка заказа перед отгрузкой: пометки для человека, не решения.

ЗАЧЕМ. Бот-продавец принимает заказы сам, и плохой заказ (подставной номер,
серия заказов за час, первый заказ на сумму в разы больше обычной) владелец
замечает, когда товар уже уехал. Здесь подтверждённый заказ сверяется с
историей магазина, и в сообщение о заказе добавляется строка «Проверьте
перед отгрузкой» с причинами.

ПРАВИЛА.
* Только пометка для человека: заказ не отменяется, клиенту ничего не
  уходит и ни о чём не сообщается, оплату ничто не трогает.
* Причины — только из своих заказов магазина, без ИИ:
  - первый заказ клиента на сумму от BIG_X медиан заказов магазина
    (нужно от MIN_HISTORY заказов за 90 дней);
  - от BURST заказов этого клиента за сутки;
  - тот же телефон был у отменённого заказа другого клиента за 90 дней.
"""
from __future__ import annotations

import logging
import re
from statistics import median
from typing import Optional

log = logging.getLogger(__name__)

BIG_X = 3
MIN_HISTORY = 10
BURST = 3

_HISTORY_SQL = """
SELECT total_cents FROM bot_sales_orders
 WHERE owner_id = $1 AND status <> 'cancelled' AND total_cents > 0 AND id <> $2
   AND created_at > NOW() - INTERVAL '90 days'
 ORDER BY created_at DESC LIMIT 500
"""

_CLIENT_SQL = """
SELECT COUNT(*) FILTER (WHERE id <> $3 AND status <> 'cancelled') AS before,
       COUNT(*) FILTER (WHERE created_at > NOW() - INTERVAL '1 day') AS day
  FROM bot_sales_orders WHERE owner_id = $1 AND customer_chat_id = $2
"""

_PHONE_SQL = """
SELECT 1 FROM bot_sales_orders
 WHERE owner_id = $1 AND customer_chat_id <> $2 AND status = 'cancelled'
   AND created_at > NOW() - INTERVAL '90 days'
   AND regexp_replace(COALESCE(contact->>'phone', ''), '[^0-9]', '', 'g') = $3
 LIMIT 1
"""


def digits(phone: Optional[str]) -> str:
    return re.sub(r"\D", "", str(phone or ""))


def reasons(total: int, history: list[int], before: int, day: int, phone_seen: bool) -> list[str]:
    """Причины проверить заказ. ЧИСТАЯ."""
    out = []
    if before == 0 and len(history) >= MIN_HISTORY and total >= BIG_X * median(history) > 0:
        out.append(f"первый заказ клиента, сумма ×{total // max(1, int(median(history)))} от обычной")
    if day >= BURST:
        out.append(f"заказов от этого клиента за сутки: {day}")
    if phone_seen:
        out.append("этот телефон уже был у отменённого заказа другого клиента")
    return out


def note(found: list[str]) -> str:
    """Строка к сообщению о заказе. ЧИСТАЯ."""
    return ("⚠️ Проверьте перед отгрузкой: " + "; ".join(found) + ".") if found else ""


async def check(pool, owner_id: int, chat_id: int, order_id: int, total: int,
                phone: Optional[str]) -> str:
    """Строка-пометка или пусто. Fail-soft: проверка не мешает заказу."""
    try:
        history = [int(r["total_cents"]) for r in await pool.fetch(_HISTORY_SQL, int(owner_id), int(order_id))]
        row = await pool.fetchrow(_CLIENT_SQL, int(owner_id), int(chat_id), int(order_id))
        d = digits(phone)
        seen = bool(len(d) >= 10 and await pool.fetchval(_PHONE_SQL, int(owner_id), int(chat_id), d))
        return note(reasons(int(total or 0), history, int(row["before"] or 0), int(row["day"] or 0), seen))
    except Exception:
        log.warning("crm_order_check: заказ %s не проверен", order_id, exc_info=True)
        return ""
