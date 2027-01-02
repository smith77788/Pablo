"""Счета выставлены и не оплачены: деньги, которые лежат на столе.

ЧТО БЫЛО. Неоплаченный счёт видно было только в карточке конкретного клиента
(services/crm_reliability.py, строка «счёт от 12.12 ещё не оплачен»). Чтобы
узнать, сколько таких счетов всего и на какую сумму, надо было открыть каждого
клиента по очереди. Продавец про такой счёт просто забывает: заказ создан,
бот своё отработал, а денег нет и напомнить некому.

КАК ТЕПЕРЬ. Один счёт в «Требует внимания»: сколько счетов ждут оплаты, на
какую сумму и какой самый старый, с дверью в заказы. Это не новая сущность —
те же ``bot_sales_orders``, тот же порог ожидания, что в карточке клиента.

ЧЕСТНОСТЬ. Суммы складываются ПО ВАЛЮТАМ. Отменённые заказы не считаются.
Счёт моложе порога — это не долг, а нормальный ход сделки, поэтому он молчит.
Очень старые счета (OLD_DAYS) тоже молчат: это уже не «забыли оплатить», а
архив, и держать их в списке срочного — значит приучить владельца его
пролистывать.
"""
from __future__ import annotations

import logging

from services.crm_reliability import UNPAID_AFTER_DAYS

log = logging.getLogger(__name__)

OLD_DAYS = 90        # дальше это архив, а не забытый счёт

_SQL = f"""
SELECT o.currency,
       COUNT(*) AS n,
       SUM(o.total_cents) AS total_cents,
       MIN(o.invoice_sent_at) AS oldest
  FROM bot_sales_orders o
 WHERE o.owner_id = $1
   AND o.invoice_sent_at IS NOT NULL
   AND o.paid_at IS NULL
   AND o.status <> 'cancelled'
   AND o.invoice_sent_at < now() - INTERVAL '{UNPAID_AFTER_DAYS} days'
   AND o.invoice_sent_at > now() - INTERVAL '{OLD_DAYS} days'
 GROUP BY o.currency
"""


# Те же счета, но строками: для напоминания об оплате нужен сам заказ.
# Условие ОДНО на обе двери — иначе цифра «счетов без оплаты» и список, по
# которому уходят напоминания, разошлись бы.
_ROWS_SQL = f"""
SELECT o.id, o.owner_id, o.bot_id, o.customer_chat_id, o.status,
       o.total_cents, o.currency, o.invoice_amount, o.invoice_currency,
       o.invoice_sent_at, o.paid_at
  FROM bot_sales_orders o
 WHERE o.owner_id = $1
   AND o.invoice_sent_at IS NOT NULL
   AND o.paid_at IS NULL
   AND o.status <> 'cancelled'
   AND o.invoice_sent_at < now() - INTERVAL '{UNPAID_AFTER_DAYS} days'
   AND o.invoice_sent_at > now() - INTERVAL '{OLD_DAYS} days'
 ORDER BY o.invoice_sent_at ASC
 LIMIT $2
"""


async def unpaid_rows(pool, owner_id: int, limit: int = 50) -> list[dict] | None:
    """Сами заказы с неоплаченными счетами, самые старые первыми.

    None — база не ответила: пустой список означал бы «напоминать некому».
    """
    try:
        rows = await pool.fetch(_ROWS_SQL, int(owner_id), max(1, int(limit)))
    except Exception:
        log.exception("unpaid_invoices.unpaid_rows owner=%s", owner_id)
        return None
    return [dict(r) for r in (rows or [])]


def summary(rows) -> dict | None:
    """Строки запроса → {count, money, oldest}. None — счетов нет.

    Чистая функция: её проверяют тесты без базы.
    """
    count = 0
    money: list[dict] = []
    oldest = None
    for r in rows or []:
        n = int(r.get("n") or 0)
        if n <= 0:
            continue
        count += n
        currency = (r.get("currency") or "").strip().upper()
        cents = int(r.get("total_cents") or 0)
        if currency and cents:
            money.append({"currency": currency, "total_cents": cents})
        when = r.get("oldest")
        if when is not None and (oldest is None or when < oldest):
            oldest = when
    if not count:
        return None
    money.sort(key=lambda x: x["currency"])
    return {"count": count, "money": money, "oldest": oldest}


async def waiting(pool, owner_id: int) -> dict | None:
    """Сколько счетов ждут оплаты и на какую сумму. Сбой — None."""
    try:
        rows = await pool.fetch(_SQL, int(owner_id))
    except Exception:
        log.exception("unpaid_invoices.waiting owner=%s", owner_id)
        return None
    return summary([dict(r) for r in (rows or [])])


def money_text(money) -> str:
    """Суммы по валютам одной строкой. Складывать валюты между собой нельзя."""
    parts = []
    for r in money or []:
        amount = int(r.get("total_cents") or 0) / 100
        parts.append(f"{amount:,.2f}".replace(",", " ").replace(".00", "")
                     + f" {r.get('currency') or ''}".rstrip())
    return " + ".join(parts)
