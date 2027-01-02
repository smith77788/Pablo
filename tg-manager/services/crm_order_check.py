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
* Сверка с договорённостями в CRM (клиент найден по telegram_user_id
  среди своих контактов владельца):
  - открытая сделка (lead/contact/proposal/negotiation) в той же валюте,
    а сумма заказа отличается от суммы сделки больше чем на DEAL_TOL;
  - наше открытое обещание со скидкой «N%», а скидки в заказе нет;
  - договорённость с клиентом (services/deal_pacts) за 30 дней в той же
    валюте, а сумма заказа отличается от неё больше чем на DEAL_TOL
    (сверка счёта с договорённостями, пункт плана 4.18).
  Сбой чтения CRM — просто нет этих причин, остальные проверки работают.
"""
from __future__ import annotations

import html
import logging
import re
from statistics import median
from typing import Optional

log = logging.getLogger(__name__)

BIG_X = 3
MIN_HISTORY = 10
BURST = 3
DEAL_TOL = 0.10
OPEN_STAGES = ("lead", "contact", "proposal", "negotiation")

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


_ORDER_SQL = """
SELECT total_cents, COALESCE(discount_cents, 0) AS discount_cents, currency
  FROM bot_sales_orders WHERE id = $1 AND owner_id = $2
"""

_DEAL_SQL = """
SELECT cc.deal_value, cc.currency FROM contact_crm cc
  JOIN unified_contacts uc ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id
 WHERE cc.owner_id = $1 AND uc.telegram_user_id = $2
   AND cc.stage IN ('lead', 'contact', 'proposal', 'negotiation')
   AND cc.deal_value > 0
 ORDER BY cc.updated_at DESC NULLS LAST LIMIT 5
"""

_PROMISES_SQL = """
SELECT p.text FROM crm_promises p
  JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = p.owner_id
 WHERE p.owner_id = $1 AND uc.telegram_user_id = $2
   AND p.who = 'us' AND p.status = 'open'
 ORDER BY p.created_at DESC LIMIT 20
"""

# Последняя договорённость с суммой: подтверждённая владельцем, отправленная
# или подтверждённая клиентом.
_PACT_SQL = """
SELECT COALESCE(p.total_cents, p.unit_cents * p.qty) AS cents, p.currency, p.quote
  FROM deal_pacts p
  JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = p.owner_id
 WHERE p.owner_id = $1 AND uc.telegram_user_id = $2
   AND p.status IN ('confirmed', 'sent', 'agreed')
   AND COALESCE(p.total_cents, p.unit_cents * p.qty) > 0
   AND p.created_at > NOW() - INTERVAL '30 days'
 ORDER BY p.created_at DESC LIMIT 5
"""

_DISCOUNT_RE = re.compile(
    r"скидк\w*\s+(?:в\s+|на\s+)?(\d{1,2})\s*%|(\d{1,2})\s*%\s*скидк", re.IGNORECASE)


def amount_mismatch(order_total_cents: int, deal_value) -> bool:
    """Сумма заказа отличается от сделки больше чем на DEAL_TOL. ЧИСТАЯ."""
    try:
        deal = float(deal_value or 0)
        order = int(order_total_cents or 0) / 100
    except (TypeError, ValueError):
        return False
    if deal <= 0 or order <= 0:
        return False
    return abs(order - deal) > DEAL_TOL * deal


def promised_discount(texts) -> Optional[int]:
    """Процент скидки из первого обещания, где он назван. ЧИСТАЯ."""
    for t in texts or []:
        m = _DISCOUNT_RE.search(str(t or ""))
        if m:
            pct = int(m.group(1) or m.group(2))
            if 0 < pct < 100:
                return pct
    return None


def money(value, currency: str) -> str:
    """«1 500 RUB» / «99.50 USD». ЧИСТАЯ."""
    v = float(value or 0)
    num = f"{v:,.0f}" if v == int(v) else f"{v:,.2f}"
    return f"{num.replace(',', ' ')} {html.escape(str(currency or ''))}".strip()


def digits(phone: Optional[str]) -> str:
    return re.sub(r"\D", "", str(phone or ""))


def reasons(total: int, history: list[int], before: int, day: int, phone_seen: bool,
            crm: Optional[dict] = None) -> list[str]:
    """Причины проверить заказ. ЧИСТАЯ.

    crm — сверка с CRM: order_cents, discount_cents, currency, deal (сумма
    открытой сделки в той же валюте или None), promised (обещанный % или None),
    pact ({cents, quote} последней договорённости в той же валюте или None).
    """
    out = []
    if before == 0 and len(history) >= MIN_HISTORY and total >= BIG_X * median(history) > 0:
        out.append(f"первый заказ клиента, сумма ×{total // max(1, int(median(history)))} от обычной")
    if day >= BURST:
        out.append(f"заказов от этого клиента за сутки: {day}")
    if phone_seen:
        out.append("этот телефон уже был у отменённого заказа другого клиента")
    crm = crm or {}
    cur = crm.get("currency") or ""
    if crm.get("deal") is not None and amount_mismatch(crm.get("order_cents") or 0, crm["deal"]):
        out.append(f"сумма заказа {money((crm.get('order_cents') or 0) / 100, cur)} "
                   f"не совпадает со сделкой в CRM ({money(crm['deal'], cur)})")
    if crm.get("promised") and int(crm.get("discount_cents") or 0) == 0:
        out.append(f"клиенту обещали скидку {int(crm['promised'])}%, в заказе её нет")
    pact = crm.get("pact") or {}
    if pact.get("cents") and amount_mismatch(crm.get("order_cents") or 0, int(pact["cents"]) / 100):
        quote = str(pact.get("quote") or "").strip()
        quote = quote if len(quote) <= 60 else quote[:59] + "…"
        out.append(f"сумма заказа {money((crm.get('order_cents') or 0) / 100, cur)}, а по договорённости "
                   f"{money(int(pact['cents']) / 100, cur)}" + (f" («{html.escape(quote)}»)" if quote else ""))
    return out


def _same_cur(a, b) -> bool:
    return bool(a) and bool(b) and str(a).strip().upper() == str(b).strip().upper()


async def load_crm(pool, owner_id: int, chat_id: int, order_id: int) -> dict:
    """Сверка заказа с CRM. Fail-soft: любой сбой — пустой словарь."""
    try:
        order = await pool.fetchrow(_ORDER_SQL, int(order_id), int(owner_id))
        if not order:
            return {}
        cur = order["currency"] or "USD"
        out = {"order_cents": int(order["total_cents"] or 0),
               "discount_cents": int(order["discount_cents"] or 0),
               "currency": cur, "deal": None, "promised": None}
        for r in await pool.fetch(_DEAL_SQL, int(owner_id), int(chat_id)):
            if _same_cur(r["currency"], cur):
                out["deal"] = float(r["deal_value"])
                break
        rows = await pool.fetch(_PROMISES_SQL, int(owner_id), int(chat_id))
        out["promised"] = promised_discount([r["text"] for r in rows])
        try:
            for r in await pool.fetch(_PACT_SQL, int(owner_id), int(chat_id)):
                if _same_cur(r["currency"], cur):
                    out["pact"] = {"cents": int(r["cents"]), "quote": r["quote"]}
                    break
        except Exception:
            log.debug("crm_order_check: договорённости для заказа %s недоступны", order_id, exc_info=True)
        return out
    except Exception:
        log.debug("crm_order_check: сверка с CRM для заказа %s пропущена", order_id, exc_info=True)
        return {}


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
        crm = await load_crm(pool, owner_id, chat_id, order_id)
        return note(reasons(int(total or 0), history, int(row["before"] or 0), int(row["day"] or 0), seen,
                            crm))
    except Exception:
        log.warning("crm_order_check: заказ %s не проверен", order_id, exc_info=True)
        return ""
