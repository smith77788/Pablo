"""Надёжность клиента (план CRM, пункт 17, первая версия).

Одна строка в «Перед разговором», паспорте клиента и подсказке «Что сделать
дальше»: платит ли клиент вовремя и не отменяет ли заказы — по его же заказам
у этого бизнеса. «5 заказов, все оплачены в тот же день» или «2 из 4 заказов
отменены», «заказ от 12.12 ещё не оплачен».

Только факты из своих заказов, без оценки человека и без отсрочки платежа
(отсрочка двигает деньги — только проект). Без ИИ: SQL и арифметика.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

_ORDERS_SQL = """
SELECT o.status, o.created_at, o.paid_at, o.invoice_sent_at
  FROM bot_sales_orders o
  JOIN unified_contacts uc ON uc.owner_id = o.owner_id AND uc.telegram_user_id = o.customer_chat_id
 WHERE o.owner_id = $1 AND uc.id = $2::uuid AND o.created_at > NOW() - INTERVAL '2 years'
 ORDER BY o.created_at
"""

UNPAID_AFTER_DAYS = 3


def _utc(v):
    if v is None:
        return None
    if isinstance(v, str):
        v = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def _orders(n: int) -> str:
    """«1 заказ», «2 заказа», «5 заказов». ЧИСТАЯ."""
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} заказ"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} заказа"
    return f"{n} заказов"


def line(rows: list[dict], now: datetime) -> Optional[str]:
    """Строка о надёжности; None — сказать нечего. ЧИСТАЯ."""
    if not rows:
        return None
    total = len(rows)
    cancelled = sum(1 for r in rows if r.get("status") == "cancelled")
    live = [r for r in rows if r.get("status") != "cancelled"]
    paid = [r for r in live if r.get("paid_at")]
    # Ждёт оплаты: выставлен счёт (или заказ создан) больше 3 дней назад и не оплачен.
    late = [r for r in live if not r.get("paid_at") and r.get("invoice_sent_at")
            and (now - _utc(r["invoice_sent_at"])).days >= UNPAID_AFTER_DAYS]
    if late:
        when = _utc(late[0]["invoice_sent_at"])
        return f"Надёжность: счёт от {when:%d.%m} ещё не оплачен"
    if total >= 2 and cancelled * 2 >= total:
        return f"Надёжность: отменено {cancelled} из {total} заказов"
    if len(paid) >= 2:
        fast = sum(1 for r in paid if (_utc(r["paid_at"]) - _utc(r["created_at"])).total_seconds() <= 86400)
        if fast == len(paid):
            return f"Надёжность: {_orders(len(paid))}, все оплачены в тот же день"
        return f"Надёжность: оплачено {_orders(len(paid))}, в тот же день — {fast}"
    return None


async def for_contact(pool, owner_id: int, contact_id: str) -> Optional[str]:
    rows = [dict(r) for r in await pool.fetch(_ORDERS_SQL, int(owner_id), str(contact_id))]
    return line(rows, datetime.now(timezone.utc))
