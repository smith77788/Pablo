"""Изобретение №38 «Оплата авторам за продажу», каркас без ставок.

Автор канала берёт деньги за публикацию, продавец платит за охват и не знает,
купил ли по этому посту хоть кто-нибудь. Поэтому хороший автор получает столько
же, сколько пустой, а продавец платит вслепую.

Здесь считается то, чего не считал никто: сколько ПОДТВЕРЖДЁННЫХ продаж принёс
каждый автор по своей ссылке с меткой.

Что здесь честно:

* **ставки здесь нет, и я её не придумываю.** Пока владелец не задал процент
  или сумму, выплата не считается вовсе: на экране стоит «ставка не задана»,
  а не ноль и не «примерно». Деньги — решение владельца;
* **никому ничего не начисляется и не списывается** этим кодом: он считает и
  показывает. Платит владелец сам, своими руками;
* считаются **только подтверждённые, неотменённые** заказы людей, пришедших по
  ссылке автора, и только после перехода;
* **суммы по валютам**, без смешивания;
* автор без продаж виден как автор без продаж, а не прячется;
* **о покупателях автору ничего не передаётся**: автор — это метка ссылки и
  числа по ней.
"""
from __future__ import annotations

import logging
from html import escape
from typing import Optional

log = logging.getLogger(__name__)

RATE_KEY = "author_rate:%s"
DAYS = 30
SHOW = 10

# Продажи по первой ссылке, с которой человек пришёл.
_SQL = """
WITH first_touch AS (
  SELECT dv.user_id, MIN(dv.visited_at) AS at,
         (ARRAY_AGG(dv.link_id ORDER BY dv.visited_at))[1] AS link_id
    FROM deep_link_visits dv
    JOIN bot_deep_links dl ON dl.id = dv.link_id
    JOIN managed_bots mb ON mb.bot_id = dl.bot_id
   WHERE mb.added_by = $1 AND dv.visited_at > NOW() - make_interval(days => $2)
   GROUP BY dv.user_id
)
SELECT dl.id AS link_id, dl.name, dl.start_param,
       COUNT(DISTINCT ft.user_id)::int AS people,
       COUNT(o.id)::int AS orders,
       o.currency,
       COALESCE(SUM(o.total_cents), 0)::bigint AS cents
  FROM first_touch ft
  JOIN bot_deep_links dl ON dl.id = ft.link_id
  LEFT JOIN bot_sales_orders o ON o.owner_id = $1
       AND o.customer_chat_id = ft.user_id
       AND o.created_at >= ft.at
       AND o.status IN ('confirmed', 'done')
 GROUP BY dl.id, dl.name, dl.start_param, o.currency
 ORDER BY dl.name
"""


def parse_rate(said: str) -> Optional[dict]:
    """Ставка словами владельца или None. ЧИСТАЯ: за него не придумываем.

    «10%» — процент с подтверждённой продажи, «50 UAH» — сумма за продажу.
    """
    raw = " ".join(str(said or "").split()).replace(",", ".")
    if not raw:
        return None
    if raw.endswith("%"):
        try:
            pct = float(raw[:-1])
        except ValueError:
            return None
        return {"kind": "percent", "value": pct} if 0 < pct <= 100 else None
    parts = raw.split()
    if len(parts) == 2:
        try:
            amount = float(parts[0])
        except ValueError:
            return None
        currency = parts[1].upper()[:8]
        if amount > 0 and currency.isalpha():
            return {"kind": "fixed", "value": amount, "currency": currency}
    return None


def payout_of(rate: Optional[dict], orders: int, cents: int, currency: str) -> Optional[int]:
    """Выплата в копейках или None — ставки нет, считать нечего. ЧИСТАЯ."""
    if not rate or orders <= 0:
        return None
    if rate["kind"] == "percent":
        return int(cents * float(rate["value"]) / 100)
    if str(rate.get("currency") or "") != str(currency or ""):
        return None  # ставка в другой валюте: пересчитывать курс я не буду
    return int(float(rate["value"]) * 100 * orders)


def rate_text(rate: Optional[dict]) -> str:
    """Как ставка выглядит владельцу. ЧИСТАЯ."""
    if not rate:
        return "ставка не задана"
    if rate["kind"] == "percent":
        value = rate["value"]
        shown = int(value) if float(value).is_integer() else value
        return f"{shown}% с подтверждённой продажи"
    value = rate["value"]
    shown = int(value) if float(value).is_integer() else value
    return f"{shown} {rate['currency']} за подтверждённую продажу"


async def rate_of(pool, owner_id: int) -> Optional[dict]:
    """Ставка владельца. Нет — None, и выплаты не считаются."""
    from database import db
    return parse_rate(str(await db.get_platform_setting(pool, RATE_KEY % int(owner_id)) or ""))


async def set_rate(pool, owner_id: int, said: str) -> Optional[dict]:
    from database import db
    rate = parse_rate(said)
    if rate is None and " ".join(str(said or "").split()):
        return None
    await db.set_platform_setting(pool, RATE_KEY % int(owner_id),
                                  " ".join(str(said or "").split()))
    return rate


async def by_author(pool, owner_id: int, days: int = DAYS) -> list[dict]:
    """Что принёс каждый автор: люди, продажи, суммы по валютам."""
    async with pool.acquire() as con:
        rows = await con.fetch(_SQL, int(owner_id), int(days))
    authors: dict[int, dict] = {}
    for row in rows:
        data = dict(row)
        link = int(data["link_id"])
        item = authors.setdefault(link, {
            "name": str(data.get("name") or data.get("start_param") or "")[:120],
            "param": str(data.get("start_param") or "")[:80],
            "people": int(data.get("people") or 0),
            "orders": 0,
            "money": {},
        })
        item["people"] = max(item["people"], int(data.get("people") or 0))
        orders = int(data.get("orders") or 0)
        item["orders"] += orders
        currency = str(data.get("currency") or "")
        if orders and currency:
            item["money"][currency] = item["money"].get(currency, 0) + int(data.get("cents") or 0)
    return sorted(authors.values(), key=lambda a: (-a["orders"], a["name"]))


def report_text(authors: list[dict], rate: Optional[dict]) -> str:
    """Экран владельца. ЧИСТАЯ."""
    head = "<b>Оплата авторам за продажу</b>\n\n"
    if not authors:
        return (head + "Пока считать нечего: по ссылкам с меткой никто не приходил.\n\n"
                "Дайте автору ссылку с меткой — и его продажи будут видны здесь.\n"
                f"Ставка: {rate_text(rate)}. Задать: /authors 10%")
    lines = [head, f"Ставка: {rate_text(rate)}.", ""]
    for author in authors[:SHOW]:
        money = ", ".join(f"{cents // 100} {cur}"
                          for cur, cents in sorted(author["money"].items())) or "0"
        lines.append(f"<b>{escape(author['name'])}</b>: пришло {author['people']}, "
                     f"продаж {author['orders']}, на {money}")
        for currency, cents in sorted(author["money"].items()):
            due = payout_of(rate, author["orders"], cents, currency)
            if due is None:
                continue
            lines.append(f"   к выплате: {due // 100} {currency}")
        if not rate:
            lines.append("   к выплате: ставка не задана, сумму не считаю")
        lines.append("")
    lines.append("Этот экран ничего никому не начисляет и не списывает: он считает. "
                 "Платите сами, когда решите.")
    return "\n".join(lines)
