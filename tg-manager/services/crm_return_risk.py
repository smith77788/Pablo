"""Риск возврата по переписке: заказы, где клиент сомневался.

ЗАЧЕМ. Заказ принят, но в переписке с ботом-продавцом клиент спрашивал
«а если не подойдёт?», «можно вернуть?», писал «сомневаюсь». Такой заказ
чаще возвращают — а возврат после отправки стоит доставки в обе стороны.
Если до отправки спокойно объяснить условия возврата и обмена, клиент
уверен в покупке. В утреннем плане появляется строка «↩️ Могут вернуть
заказ» с именами — владелец сам решает, написать ли клиенту.

ПРАВИЛА.
* Только заказы бота-продавца владельца (bot_sales_orders) в статусе
  new/confirmed — ещё не отправлены и не закрыты, — за последние 7 дней.
* Смотрим только реплики самого клиента (role = 'user') в его диалоге с
  этим ботом (bot_sales_dialogs). Ответы бота не считаются.
* Без ИИ: только регулярные выражения. Клиентам ничего не уходит.
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

OPEN = ("new", "confirmed")
DAYS = 7
MAX_ORDERS = 200
QUOTE_MAX = 200

# Сомнение или вопрос о возврате/обмене. Русский, немного украинского и
# английского. Текст заранее в нижнем регистре и с «ё» → «е».
# «вернуть» — отдельным словом: «вернусь к вам позже» и «вернуться к
# вопросу» — не про возврат товара.
_DOUBT = re.compile(
    r"если\s+(?:\w+\s+){0,2}не\s+подойд"
    r"|(?<!\w)(?:вернуть|верните|вернете|вернет)(?!\w)"
    r"|(?<!\w)возврат"
    r"|(?<!\w)не\s+уверен"
    r"|(?<!\w)(?<!не\s)сомнева"
    r"|(?<!\w)вдруг\s+не(?!\w)"
    r"|если\s+(?:\w+\s+){0,2}не\s+понрав"
    r"|(?<!\w)обмен(?:ять|яете|яем|а|у|ом)?(?!\w)"
    r"|поменять\s+потом|потом\s+поменять|можно\s+(?:ли\s+)?(?:будет\s+)?поменять"
    # украинский
    r"|якщо\s+не\s+(?:підійде|сподоба)"
    r"|(?<!\w)повернути(?!\w)|(?<!\w)повернення"
    r"|(?<!\w)не\s+впевнен"
    r"|(?<!\w)(?<!не\s)сумнів"
    r"|(?<!\w)обмін"
    # английский
    r"|(?<![a-z])refund"
    r"|(?<![a-z])return(?:s|ed|ing)?(?![a-z])"
)


def doubts(text) -> bool:
    """Есть ли в реплике сомнение или вопрос о возврате/обмене. ЧИСТАЯ."""
    if not isinstance(text, str) or not text:
        return False
    return bool(_DOUBT.search(text.lower().replace("ё", "е")))


def _history(raw) -> list:
    """История диалога: список, JSON-строка или дважды закодированная строка."""
    for _ in range(2):
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                return []
    return raw if isinstance(raw, list) else []


def _name(order: dict) -> str:
    name = str(order.get("customer_name") or "").strip()
    if name:
        return name
    user = str(order.get("customer_username") or "").strip().lstrip("@")
    return f"@{user}" if user else "без имени"


def _doubt_quote(history) -> str:
    """Первая реплика клиента с сомнением, его СЛОВАМИ. ЧИСТАЯ.

    Это цитата клиента, а не указание боту: наружу она идёт как данные и на
    экране экранируется. Длинную режем — в карточке нужна суть, а не
    переписка.
    """
    for m in _history(history):
        if isinstance(m, dict) and m.get("role") == "user" and doubts(m.get("content")):
            return str(m.get("content") or "").strip()[:QUOTE_MAX]
    return ""


def flagged(orders: list[dict], dialogs: list[dict]) -> list[dict]:
    """Открытые заказы, где клиент сомневался: [{order_id, name, quote,
    bot_id, chat_id}], по одному на клиента (самый свежий заказ первым из
    списка). ЧИСТАЯ.

    Цитата и адрес диалога добавлены для экрана мини-аппа: в утреннем плане
    было только число и несколько имён, и открыть переписку было неоткуда.
    """
    client_said = {}
    for d in dialogs:
        key = (d.get("bot_id"), d.get("customer_chat_id"))
        client_said[key] = _doubt_quote(d.get("history"))
    out, seen = [], set()
    for o in orders:
        key = (o.get("bot_id"), o.get("customer_chat_id"))
        if o.get("status") not in OPEN or key in seen or not client_said.get(key):
            continue
        seen.add(key)
        out.append({"order_id": o.get("id"), "name": _name(o),
                    "quote": client_said[key],
                    "bot_id": o.get("bot_id"), "chat_id": o.get("customer_chat_id"),
                    "status": o.get("status")})
    return out


_ORDERS_SQL = f"""
SELECT id, bot_id, customer_chat_id, customer_name, customer_username, status
  FROM bot_sales_orders
 WHERE owner_id = $1 AND status IN ('new', 'confirmed')
   AND created_at > NOW() - INTERVAL '{DAYS} days'
 ORDER BY created_at DESC
 LIMIT {MAX_ORDERS}
"""

_DIALOGS_SQL = f"""
SELECT d.bot_id, d.customer_chat_id, d.history
  FROM bot_sales_dialogs d
 WHERE d.owner_id = $1
   AND EXISTS (SELECT 1 FROM bot_sales_orders o
                WHERE o.owner_id = d.owner_id AND o.bot_id = d.bot_id
                  AND o.customer_chat_id = d.customer_chat_id
                  AND o.status IN ('new', 'confirmed')
                  AND o.created_at > NOW() - INTERVAL '{DAYS} days')
"""


async def for_owner(pool, owner_id: int) -> list[dict]:
    """Заказы владельца с риском возврата по переписке."""
    orders = [dict(r) for r in await pool.fetch(_ORDERS_SQL, int(owner_id))]
    if not orders:
        return []
    dialogs = [dict(r) for r in await pool.fetch(_DIALOGS_SQL, int(owner_id))]
    return flagged(orders, dialogs)
