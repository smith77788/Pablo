"""Скрытые оптовики (план CRM, повторные продажи, четвёртый список).

ЗАЧЕМ. Среди обычных покупателей бывают те, кто на деле берёт оптом: часто
заказывает и каждый раз намного больше обычного чека или помногу штук одной
позиции. Владелец их не замечает, и они покупают по рознице или уходят к тому,
кто предложил опт. Недельная сводка называет таких клиентов, чтобы владелец
сам решил, предлагать ли им оптовые условия.

ПРАВИЛО (за 90 дней, только не отменённые заказы бота-продавца):
* у клиента не меньше 3 заказов в одной валюте;
* и либо его обычный (медианный) заказ не меньше чем в 3 раза больше
  обычного заказа магазина в той же валюте, либо хотя бы в одном заказе
  было 10 штук одной позиции и больше;
* валюты не смешиваем; если у магазина в этой валюте меньше 10 заказов,
  сравнивать не с чем — молчим.

ПРАВИЛА ПРОДУКТА. Только клиенты, которые сами писали боту. Клиентам ничего
не уходит: это строка для владельца, решение за ним. Без ИИ: SQL и арифметика.
"""
from __future__ import annotations

import html
import json
from collections import defaultdict
from typing import Optional

DAYS = 90
MIN_ORDERS = 3          # заказов у клиента в одной валюте
TIMES = 3               # во сколько раз обычный заказ больше обычного по магазину
BULK_QTY = 10           # штук одной позиции в одном заказе
SHOP_MIN_ORDERS = 10    # заказов магазина в валюте, чтобы было с чем сравнивать
SHOW = 3                # имён в строке

_ORDERS_SQL = f"""
SELECT customer_chat_id, customer_name, customer_username, items, total_cents, currency
  FROM bot_sales_orders
 WHERE owner_id = $1 AND status <> 'cancelled'
   AND created_at > NOW() - INTERVAL '{DAYS} days'
 ORDER BY created_at DESC
 LIMIT 50000
"""


def _median(values: list) -> Optional[float]:
    """Медиана; None для пустого списка. ЧИСТАЯ."""
    vals = sorted(float(v) for v in values)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2


def _items(raw) -> list:
    """Позиции заказа: список или JSON-строка со списком. ЧИСТАЯ."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    return raw if isinstance(raw, list) else []


def max_qty(order: dict) -> int:
    """Больше всего штук одной позиции в заказе. ЧИСТАЯ."""
    best = 0
    for it in _items(order.get("items")):
        if not isinstance(it, dict):
            continue
        try:
            best = max(best, int(it.get("qty") or 0))
        except (TypeError, ValueError):
            continue
    return best


def _cur(order: dict) -> str:
    return str(order.get("currency") or "").strip().upper()


def shop_medians(orders: list[dict]) -> dict[str, float]:
    """Обычный заказ магазина по валютам; валюты с малым числом заказов — мимо. ЧИСТАЯ."""
    by_cur: dict[str, list] = defaultdict(list)
    for o in orders:
        by_cur[_cur(o)].append(int(o.get("total_cents") or 0))
    out = {}
    for cur, totals in by_cur.items():
        med = _median(totals)
        if len(totals) >= SHOP_MIN_ORDERS and med and med > 0:
            out[cur] = med
    return out


def signal(client_orders: list[dict], shop_median: Optional[float]) -> Optional[dict]:
    """Признак опта по заказам клиента в одной валюте. None — не похоже. ЧИСТАЯ.

    {"orders": N, "times": K или None, "qty": Q или None}."""
    if not shop_median or shop_median <= 0 or len(client_orders) < MIN_ORDERS:
        return None
    med = _median([int(o.get("total_cents") or 0) for o in client_orders]) or 0
    times = med / shop_median
    qty = max(max_qty(o) for o in client_orders)
    big, bulk = times >= TIMES, qty >= BULK_QTY
    if not (big or bulk):
        return None
    return {"orders": len(client_orders), "times": int(times) if big else None,
            "qty": qty if bulk else None}


def is_wholesale(client_orders: list[dict], shop_median: Optional[float]) -> bool:
    """Похож ли клиент на оптовика (заказы в одной валюте). ЧИСТАЯ."""
    return signal(client_orders, shop_median) is not None


def _name(orders: list[dict]) -> str:
    for o in orders:
        n = str(o.get("customer_name") or "").strip()
        if n:
            return n
    for o in orders:
        u = str(o.get("customer_username") or "").strip().lstrip("@")
        if u:
            return "@" + u
    return "без имени"


def find(orders: list[dict]) -> list[dict]:
    """Похожие на оптовиков, самые частые первыми. Заказы — свежие первыми. ЧИСТАЯ."""
    medians = shop_medians(orders)
    groups: dict[tuple, list] = defaultdict(list)
    by_chat: dict = defaultdict(list)
    for o in orders:
        if o.get("customer_chat_id") is not None:
            groups[(o["customer_chat_id"], _cur(o))].append(o)
            by_chat[o["customer_chat_id"]].append(o)
    found: dict = {}
    for (chat, cur), client in groups.items():
        s = signal(client, medians.get(cur))
        if not s:
            continue
        prev = found.get(chat)
        if prev is None or (s["orders"], s["times"] or 0) > (prev["orders"], prev["times"] or 0):
            found[chat] = {**s, "name": _name(by_chat[chat])}
    return sorted(found.values(), key=lambda s: (-s["orders"], -(s["times"] or 0), -(s["qty"] or 0)))


def _plural(n: int, one: str, few: str, many: str) -> str:
    """Склонение по числу: 1 заказ, 2 заказа, 5 заказов. ЧИСТАЯ."""
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def orders_word(n: int) -> str:
    """«1 заказ», «2 заказа», «5 заказов». ЧИСТАЯ."""
    return f"{n} {_plural(n, 'заказ', 'заказа', 'заказов')}"


def _who(s: dict) -> str:
    name = html.escape(str(s["name"]))
    if s.get("times"):
        t = s["times"]
        return (f"{name} ({orders_word(s['orders'])}, обычно в {t} "
                f"{_plural(t, 'раз', 'раза', 'раз')} больше среднего)")
    return f"{name} (по {s['qty']} шт.)"


def line(found: list[dict]) -> Optional[str]:
    """Строка недельной сводки. None — никого. ЧИСТАЯ."""
    if not found:
        return None
    names = ", ".join(_who(s) for s in found[:SHOW])
    more = len(found) - SHOW
    if more > 0:
        names += f" и ещё {more}"
    return (f"📦 Похоже на оптовиков: {names}. Стоит предложить оптовые условия — "
            f"решаете вы, клиентам ничего не уходит.")


async def weekly_line(pool, owner_id: int) -> Optional[str]:
    rows = await pool.fetch(_ORDERS_SQL, int(owner_id))
    return line(find([dict(r) for r in rows]))
