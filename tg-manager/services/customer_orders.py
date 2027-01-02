"""Что этот человек у нас покупал — прямо в переписке.

ЧТО БЫЛО. Оператор открывал разговор и видел стадию сделки и сумму из
карточки CRM (``contact_crm``), но НИЧЕГО про реальные заказы у бота-продавца
(``bot_sales_orders``). То есть человеку, у которого уже висит неоплаченный
счёт, отвечали как незнакомцу: ни «напомнить об оплате», ни «спасибо за
покупку». Заказы лежали в другом разделе, в двух тапах, а на разборе очереди
из сотен разговоров в них не ходят.

КАК ТЕПЕРЬ. В шапке переписки одна строка: сколько человек оплатил и на
сколько, и ждёт ли оплаты счёт. Новой сущности нет — те же заказы бота, тот
же порог ожидания счёта, что в «Требует внимания» и в утреннем плане.

ЧЕСТНОСТЬ. Суммы складываются ПО ВАЛЮТАМ. Отменённые заказы не считаются.
Сбой чтения — ключа нет вовсе: пустая строка читалась бы как «ничего не
покупал», а это прямая ложь про покупателя.

СВЯЗЬ. Заказ бота хранит ``customer_chat_id`` — в личной переписке это тот же
номер пользователя Telegram, что и собеседник во флоте или Хранилище. Поэтому
сшивка по номеру, а не по карточке: карточки у покупателя может не быть вовсе.
"""
from __future__ import annotations

import logging

from services.crm_reliability import UNPAID_AFTER_DAYS

log = logging.getLogger(__name__)

_SQL = f"""
SELECT o.currency,
       o.invoice_currency,
       COUNT(*) FILTER (WHERE o.paid_at IS NOT NULL) AS paid_n,
       SUM(o.total_cents) FILTER (WHERE o.paid_at IS NOT NULL) AS paid_cents,
       MAX(o.paid_at) AS last_paid_at,
       COUNT(*) FILTER (
           WHERE o.paid_at IS NULL AND o.invoice_sent_at IS NOT NULL
             AND o.status <> 'cancelled') AS waiting_n,
       SUM(o.total_cents) FILTER (
           WHERE o.paid_at IS NULL AND o.invoice_sent_at IS NOT NULL
             AND o.status <> 'cancelled') AS waiting_cents,
       COUNT(*) FILTER (
           WHERE o.paid_at IS NULL AND o.invoice_sent_at IS NOT NULL
             AND o.invoice_amount > 0 AND NULLIF(TRIM(o.invoice_currency), '') IS NOT NULL
             AND o.status <> 'cancelled') AS waiting_invoice_n,
       SUM(o.invoice_amount) FILTER (
           WHERE o.paid_at IS NULL AND o.invoice_sent_at IS NOT NULL
             AND o.invoice_amount > 0 AND NULLIF(TRIM(o.invoice_currency), '') IS NOT NULL
             AND o.status <> 'cancelled') AS waiting_invoice_amount,
       MIN(o.invoice_sent_at) FILTER (
           WHERE o.paid_at IS NULL AND o.invoice_sent_at IS NOT NULL
             AND o.status <> 'cancelled') AS oldest_invoice_at,
       (array_agg(o.id ORDER BY o.invoice_sent_at) FILTER (
           WHERE o.paid_at IS NULL AND o.invoice_sent_at IS NOT NULL
             AND o.status <> 'cancelled'))[1] AS waiting_first_id
  FROM bot_sales_orders o
 WHERE o.owner_id = $1
   AND o.customer_chat_id = $2
   AND o.status <> 'cancelled'
 GROUP BY o.currency, o.invoice_currency
"""


def _money(bag) -> list[dict]:
    """{валюта: копейки} → список по валютам, в одном порядке всегда."""
    return [{"currency": c, "total_cents": int(v)}
            for c, v in sorted(bag.items()) if c and int(v)]


def summary(rows) -> dict | None:
    """Строки запроса → сводка по покупателю. None — заказов нет вовсе.

    Чистая функция: её проверяют тесты без базы.
    """
    paid_n = waiting_n = waiting_invoice_n = 0
    paid: dict[str, int] = {}
    wait: dict[str, int] = {}
    invoices: dict[str, int] = {}
    last_paid_at = None
    oldest_invoice_at = None
    waiting_order_id = None
    for r in rows or []:
        cur = (r.get("currency") or r.get("invoice_currency") or "").strip().upper()
        n = int(r.get("paid_n") or 0)
        if n > 0:
            paid_n += n
            cents = int(r.get("paid_cents") or 0)
            if cur and cents:
                paid[cur] = paid.get(cur, 0) + cents
            when = r.get("last_paid_at")
            if when is not None and (last_paid_at is None or when > last_paid_at):
                last_paid_at = when
        w = int(r.get("waiting_n") or 0)
        if w > 0:
            waiting_n += w
            cents = int(r.get("waiting_cents") or 0)
            if cur and cents:
                wait[cur] = wait.get(cur, 0) + cents
            # Recorded invoice amount is not catalog value. XTR uses whole Stars.
            invoice_cur = (r.get("invoice_currency") or "").strip().upper()
            invoice_n = int(r.get("waiting_invoice_n") or 0)
            invoice_amount = int(r.get("waiting_invoice_amount") or 0)
            if invoice_cur and invoice_n > 0 and invoice_amount > 0:
                waiting_invoice_n += invoice_n
                invoices[invoice_cur] = invoices.get(invoice_cur, 0) + invoice_amount
            when = r.get("oldest_invoice_at")
            if when is not None and (oldest_invoice_at is None
                                     or when < oldest_invoice_at):
                oldest_invoice_at = when
                # Самый старый неоплаченный счёт — тот, про который напомнят:
                # напоминание уходит ЧЕЛОВЕКУ, и выбирать, какой именно счёт,
                # на разборе очереди никто не станет.
                waiting_order_id = int(r.get("waiting_first_id") or 0) or None
    if not paid_n and not waiting_n:
        return None
    return {
        "paid_n": paid_n,
        "paid_money": _money(paid),
        "last_paid_at": last_paid_at,
        "waiting_n": waiting_n,
        "waiting_money": _money(wait),
        "waiting_invoice_n": waiting_invoice_n,
        "waiting_invoice_amounts": [
            {"currency": c, "amount_minor": v} for c, v in sorted(invoices.items())],
        "oldest_invoice_at": oldest_invoice_at,
        "waiting_order_id": waiting_order_id,
    }


# Сколько людей разбираем за раз. Список новых людей приходит страницами, и
# больше страницы нам никогда не нужно.
MAX_PEERS = 500

_MANY_SQL = _SQL.replace("AND o.customer_chat_id = $2",
                         "AND o.customer_chat_id = ANY($2::bigint[])").replace(
    "GROUP BY o.currency, o.invoice_currency",
    "GROUP BY o.customer_chat_id, o.currency, o.invoice_currency").replace(
    "SELECT o.currency,", "SELECT o.customer_chat_id,\n       o.currency,")


async def for_peers(pool, owner_id: int, peer_ids) -> dict:
    """Сводки по многим собеседникам разом: {номер: сводка}.

    Нужна списку новых людей: ходить в базу за каждой строкой — это полсотни
    запросов на экран. Пустой словарь означает «ни про кого ничего не знаем»,
    и список тогда просто молчит, а не говорит «никто не покупал».
    """
    ids = []
    for x in (peer_ids or []):
        try:
            n = int(x or 0)
        except (TypeError, ValueError):
            continue
        if n > 0 and n not in ids:
            ids.append(n)
        if len(ids) >= MAX_PEERS:
            break
    if not ids:
        return {}
    try:
        rows = await pool.fetch(_MANY_SQL, int(owner_id), ids)
    except Exception:
        log.warning("customer_orders.for_peers owner=%s", owner_id, exc_info=True)
        return {}
    by_peer: dict[int, list[dict]] = {}
    for r in (rows or []):
        d = dict(r)
        by_peer.setdefault(int(d.get("customer_chat_id") or 0), []).append(d)
    out = {}
    for pid, group in by_peer.items():
        got = summary(group)
        if got:
            out[pid] = got
    return out


async def for_peer(pool, owner_id: int, peer_user_id: int) -> dict | None:
    """Заказы этого собеседника. None — заказов нет ИЛИ база не ответила.

    Сбой и пустота здесь намеренно неразличимы для экрана: в обоих случаях
    строки нет, то есть продукт молчит, а не выдаёт «ничего не покупал».
    """
    pid = int(peer_user_id or 0)
    if pid <= 0:
        return None
    try:
        rows = await pool.fetch(_SQL, int(owner_id), pid)
    except Exception:
        log.warning("customer_orders.for_peer owner=%s", owner_id, exc_info=True)
        return None
    d = summary([dict(r) for r in (rows or [])])
    if d and d.get("waiting_order_id"):
        # Напоминание по этому счёту уже уходило сегодня? Иначе переписка
        # предлагала бы тап, который сервер всё равно отклонит.
        try:
            from database import db as _db
            from services.sales_orders import REMIND_EVERY_S

            key = f"pay_remind:{int(d['waiting_order_id'])}"
            seen = await _db.notify_dedup_seen(pool, int(owner_id), [key],
                                               REMIND_EVERY_S)
            if seen is None:
                # Не знаем — значит не предлагаем: тап всё равно отклонят.
                d = {**d, "reminded_at": None, "remind_unknown": True}
            elif seen.get(key) is not None:
                d = {**d, "reminded_at": seen[key]}
        except Exception:
            d = {**d, "reminded_at": None, "remind_unknown": True}
            log.warning("customer_orders: отметка напоминания не прочитана",
                        exc_info=True)
    return d


def note(d) -> str:
    """Одна строка для шапки переписки. Пусто — говорить нечего."""
    if not d:
        return ""
    from services.unpaid_invoices import money_text

    parts = []
    if int(d.get("paid_n") or 0) > 0:
        money = money_text(d.get("paid_money"))
        parts.append(f"оплачено заказов: {int(d['paid_n'])}"
                     + (f" на {money}" if money else ""))
    if int(d.get("waiting_n") or 0) > 0:
        count = int(d['waiting_n'])
        known = int(d.get("waiting_invoice_n") or 0)
        amounts = d.get("waiting_invoice_amounts") or []
        text = f"ждёт оплаты: {count}"
        if known and amounts:
            billed = []
            for row in amounts:
                currency = row['currency']
                minor = int(row['amount_minor'])
                if currency == 'XTR':
                    value = f"{minor:,}".replace(',', ' ')
                    billed.append(f"{value} XTR")
                elif currency in {"RUB", "USD", "EUR", "UAH", "KZT"}:
                    billed.append(money_text([{'currency': currency, 'total_cents': minor}]))
                else:
                    # The catalog accepts arbitrary codes; unknown exponents must
                    # not be silently interpreted as two decimal places.
                    billed.append(f"{minor:,}".replace(',', ' ') + f" мин. ед. {currency}")
            text += "; выставлено: " + " + ".join(billed)
            if known < count:
                text += f" ({known} из {count} счетов)"
        else:
            # Legacy rows without a complete invoice receipt retain order value,
            # explicitly labelled; never invent a billed amount or currency.
            money = money_text(d.get("waiting_money"))
            if money:
                text += f"; стоимость заказов: {money}"
        parts.append(text)
    return "; ".join(parts)


def overdue(d) -> bool:
    """Счёт ждёт дольше порога — значит про него, похоже, забыли.

    Порог ОДИН с «Требует внимания» и утренним планом: иначе переписка
    кричала бы о счёте, который для остального продукта идёт нормально.
    """
    if not d or int(d.get("waiting_n") or 0) <= 0:
        return False
    when = d.get("oldest_invoice_at")
    if when is None:
        return False
    import datetime as _dt

    if getattr(when, "tzinfo", None) is None:
        when = when.replace(tzinfo=_dt.timezone.utc)
    now = _dt.datetime.now(_dt.timezone.utc)
    return (now - when).days >= int(UNPAID_AFTER_DAYS)
