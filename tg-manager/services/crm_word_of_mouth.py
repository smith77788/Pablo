"""Сарафан с открытой меткой (план CRM, пункт 8), без ИИ.

ЗАЧЕМ. Довольный покупатель охотно советует магазин, но дальше слов дело
не идёт, и владелец не знает, кто привёл новых людей. Бот-продавец уже
умеет ссылки вида t.me/<бот>?start=ref<id> (services/auto_responder
записывает таблицу referrals). Здесь две вещи:

* в черновик просьбы об отзыве (services/crm_aftercare) добавляется личная
  ссылка клиента «для друзей» — метка открытая, видно, от кого человек
  пришёл, ничего не спрятано;
* недельная сводка (services/crm_weekly) говорит, сколько людей пришло по
  ссылкам клиентов за 30 дней, сколько из них заказали и на какую сумму,
  и по чьей ссылке пришло больше всех.

ПРАВИЛА.
* Только боты владельца и люди, которые сами написали боту.
* Клиенту ничего не уходит само: ссылка — часть черновика, отправляет
  человек. Наград и денег за приглашение нет: это решает владелец.
* Заказ считается, если он сделан после прихода по ссылке и не отменён.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Optional

log = logging.getLogger(__name__)

LOOKBACK_DAYS = 30

_USERNAME = re.compile(r"^[A-Za-z0-9_]{5,32}$")

# Бот, через который клиент покупал последним.
_BOT_SQL = """
SELECT b.username FROM bot_sales_orders o
  JOIN managed_bots b ON b.bot_id = o.bot_id AND b.added_by = $1
 WHERE o.owner_id = $1 AND o.customer_chat_id = $2
   AND b.is_active AND b.username IS NOT NULL
 ORDER BY o.created_at DESC LIMIT 1
"""

_R = f"""
SELECT r.referrer_user_id, r.referred_user_id, r.created_at
  FROM referrals r JOIN managed_bots b ON b.bot_id = r.bot_id
 WHERE b.added_by = $1 AND r.created_at > NOW() - INTERVAL '{LOOKBACK_DAYS} days'
"""

_O = """
SELECT r.referrer_user_id, r.referred_user_id, o.currency, o.total_cents
  FROM r JOIN bot_sales_orders o
    ON o.owner_id = $1 AND o.customer_chat_id = r.referred_user_id
   AND o.status <> 'cancelled' AND o.created_at >= r.created_at
"""

PEOPLE_SQL = f"""
WITH r AS ({_R}), o AS ({_O})
SELECT r.referrer_user_id AS ref,
       COUNT(DISTINCT r.referred_user_id) AS people,
       COUNT(DISTINCT o.referred_user_id) AS buyers,
       (SELECT NULLIF(TRIM(x.customer_name), '') FROM bot_sales_orders x
         WHERE x.owner_id = $1 AND x.customer_chat_id = r.referrer_user_id
         ORDER BY x.created_at DESC LIMIT 1) AS name
  FROM r LEFT JOIN o ON o.referred_user_id = r.referred_user_id
 GROUP BY r.referrer_user_id
"""

MONEY_SQL = f"""
WITH r AS ({_R}), o AS ({_O})
SELECT UPPER(COALESCE(currency, '')) AS currency, SUM(total_cents) AS cents
  FROM o GROUP BY 1
"""


def friend_link(username: Optional[str], chat_id) -> Optional[str]:
    """Личная ссылка клиента для друзей. ЧИСТАЯ."""
    u = (username or "").lstrip("@")
    try:
        cid = int(chat_id)
    except (TypeError, ValueError):
        return None
    if not _USERNAME.match(u) or cid <= 0:
        return None
    return f"https://t.me/{u}?start=ref{cid}"


def _came(n: int) -> str:
    """«пришёл 1 человек», «пришли 3 человека», «пришли 5 человек». ЧИСТАЯ."""
    if n % 10 == 1 and n % 100 != 11:
        return f"пришёл {n} человек"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"пришли {n} человека"
    return f"пришли {n} человек"


def _money(cents: int) -> str:
    return f"{round(cents / 100):,}".replace(",", " ")


def line(people: list[dict], money: list[dict]) -> Optional[str]:
    """Строка недельной сводки. None — по ссылкам клиентов никто не пришёл. ЧИСТАЯ."""
    rows = [p for p in people or [] if int(p.get("people") or 0) > 0]
    total = sum(int(p["people"]) for p in rows)
    if not total:
        return None
    buyers = sum(int(p.get("buyers") or 0) for p in rows)
    text = f"🗣 Сарафан за месяц: по ссылкам клиентов {_came(total)}"
    if buyers:
        sums = ", ".join(f"{_money(int(m['cents']))} {m['currency']}".strip()
                         for m in sorted(money or [], key=lambda m: -int(m.get("cents") or 0))
                         if int(m.get("cents") or 0) > 0)
        text += f", заказали {buyers}" + (f" на {sums}" if sums else "")
    top = max(rows, key=lambda p: (int(p["people"]), int(p.get("buyers") or 0)))
    if int(top["people"]) >= 2:
        who = html.escape(top.get("name") or "без имени")
        text += f". Больше всех людей по ссылке клиента: {who} ({int(top['people'])})"
    return text + "."


async def link_for(pool, owner_id: int, chat_id) -> Optional[str]:
    """Ссылка для черновика просьбы об отзыве; None — бота с именем нет."""
    if not chat_id:
        return None
    username = await pool.fetchval(_BOT_SQL, int(owner_id), int(chat_id))
    return friend_link(username, chat_id)


async def weekly_line(pool, owner_id: int) -> Optional[str]:
    people = [dict(r) for r in await pool.fetch(PEOPLE_SQL, int(owner_id))]
    if not people:
        return None
    money = [dict(r) for r in await pool.fetch(MONEY_SQL, int(owner_id))]
    return line(people, money)
