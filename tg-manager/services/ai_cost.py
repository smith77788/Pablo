"""Изобретение №37 «Цена ошибки ИИ».

«Стоит ли доверять ИИ?» — главный вопрос владельца, и обычно на него отвечают
словами про «точность 95%». Это ничего не значит: важно, сколько стоила бы
каждая ошибка и что с ней стало.

Здесь каждая пойманная ошибка продавца пересчитана в деньги — и сразу сказано,
чем кончилась: ответ переписан, клиент получил верную цену, деньги не
потеряны.

Что здесь честно:

* считаются **только пойманные** ошибки: те, что проверка (`services/sales_guard`)
  остановила до клиента. Про непойманные здесь не говорится ни слова — их
  величину никто не знает;
* это **предотвращённая** цена, а не потеря: экран прямо говорит, что деньги
  остались у бизнеса, а не ушли;
* цена ошибки в цене — **разница с ближайшей ценой прайса**, то есть ровно
  то, что бизнес недополучил бы. Если прайса нет, цена не считается, и так и
  сказано;
* цена ошибки в скидке — процент сверх лимита от **своего** среднего чека, и
  названа оценкой;
* суммы **по валютам**;
* дежурная фраза вместо ответа ошибкой в деньгах не считается: денег она не
  стоит, она стоит клиента, и это сказано отдельно.
"""
from __future__ import annotations

import logging
import re
from html import escape
from typing import Optional

log = logging.getLogger(__name__)

DAYS = 30
LIMIT = 200
SHOW = 5
PRICE = "price"
DISCOUNT = "discount"
INJECTION = "injection"

_FIXED = {
    PRICE: "ответ переписан, клиент получил цену из прайса",
    DISCOUNT: "ответ переписан, скидка не вышла за ваш лимит",
    INJECTION: "попытка подменить инструкции отбита, ответ обычный",
}


def named_cents(detail: str) -> list[int]:
    """Суммы, которые модель назвала не из прайса. ЧИСТАЯ."""
    out = []
    for raw in re.findall(r"\d+", str(detail or "")):
        try:
            value = int(raw)
        except ValueError:
            continue
        if value > 0:
            out.append(value)
    return out


def named_percents(detail: str) -> list[int]:
    """Проценты скидки сверх лимита. ЧИСТАЯ."""
    return [int(p) for p in re.findall(r"(\d{1,3})\s*%", str(detail or ""))
            if 0 < int(p) <= 100]


def price_gap(named: int, catalogue: list[int]) -> Optional[int]:
    """Разница с ближайшей ценой прайса. ЧИСТАЯ.

    Прайса нет — None: придумывать «цену ошибки» не из чего.
    """
    prices = [int(p) for p in (catalogue or []) if int(p) > 0]
    if not prices or named <= 0:
        return None
    nearest = min(prices, key=lambda p: abs(p - named))
    return abs(nearest - named)


def discount_cost(percent: int, limit: int, avg_cents: int) -> Optional[int]:
    """Чего стоила бы скидка сверх лимита. ЧИСТАЯ. Оценка по своему чеку."""
    if avg_cents <= 0 or percent <= limit:
        return None
    return int(avg_cents * (percent - int(limit)) / 100)


async def catalogue(pool, owner_id: int) -> dict[str, list[int]]:
    """Цены прайса владельца по валютам."""
    rows = await pool.fetch(
        "SELECT price_cents, currency FROM bot_sales_products"
        " WHERE owner_id=$1 AND is_active AND price_cents > 0", int(owner_id))
    out: dict[str, list[int]] = {}
    for row in rows:
        data = dict(row)
        code = (data.get("currency") or "").upper() or "?"
        out.setdefault(code, []).append(int(data["price_cents"]))
    return out


async def average_order(pool, owner_id: int, days: int = 90) -> dict[str, int]:
    """Средний чек по валютам — для оценки цены лишней скидки."""
    rows = await pool.fetch(
        "SELECT currency, AVG(total_cents)::bigint AS avg FROM bot_sales_orders"
        " WHERE owner_id=$1 AND status <> 'cancelled' AND total_cents > 0"
        f" AND created_at > NOW() - ($2 || ' days')::interval"
        " GROUP BY currency", int(owner_id), str(int(days)))
    return {(dict(r)["currency"] or "?").upper(): int(dict(r)["avg"] or 0)
            for r in rows}


async def discount_limit(pool, owner_id: int) -> int:
    row = await pool.fetchrow(
        "SELECT discount_max_percent FROM bot_sales_personas WHERE owner_id=$1"
        " ORDER BY is_active DESC, id LIMIT 1", int(owner_id))
    try:
        return int(dict(row).get("discount_max_percent") or 0) if row else 0
    except (TypeError, ValueError):
        return 0


async def mistakes(pool, owner_id: int, days: int = DAYS) -> list[dict]:
    """Пойманные ошибки продавца с ценой каждой."""
    rows = await pool.fetch(
        "SELECT guard, guard_detail, created_at FROM ai_reply_log"
        " WHERE owner_id=$1 AND guard IS NOT NULL AND guard <> ''"
        f" AND created_at > NOW() - ($2 || ' days')::interval"
        " ORDER BY created_at DESC LIMIT $3",
        int(owner_id), str(int(days)), LIMIT)
    prices = await catalogue(pool, int(owner_id))
    checks = await average_order(pool, int(owner_id))
    limit = await discount_limit(pool, int(owner_id))
    main = sorted(prices, key=lambda c: -len(prices[c]))[0] if prices else ""
    out = []
    for row in rows:
        data = dict(row)
        kind = str(data.get("guard") or "")
        detail = str(data.get("guard_detail") or "")
        cost: Optional[int] = None
        code = main or (sorted(checks) or [""])[0]
        if kind == PRICE:
            gaps = [price_gap(c, prices.get(main or "", [])) for c in named_cents(detail)]
            real = [g for g in gaps if g is not None]
            cost = max(real) if real else None
        elif kind == DISCOUNT:
            code = code or (sorted(checks) or [""])[0]
            costs = [discount_cost(p, limit, checks.get(code, 0))
                     for p in named_percents(detail)]
            real = [c for c in costs if c]
            cost = max(real) if real else None
        out.append({"kind": kind, "detail": detail, "cost": cost,
                    "currency": code if cost else "",
                    "fixed": _FIXED.get(kind, "ответ проверен до отправки"),
                    "at": data.get("created_at")})
    return out


def totals(rows: list[dict]) -> dict[str, int]:
    """Предотвращённые деньги ПО ВАЛЮТАМ. ЧИСТАЯ."""
    out: dict[str, int] = {}
    for row in rows:
        if not row.get("cost"):
            continue
        code = row.get("currency") or "?"
        out[code] = out.get(code, 0) + int(row["cost"])
    return out


async def stock_answers(pool, owner_id: int, days: int = DAYS) -> int:
    """Сколько раз клиент получил дежурную фразу: это стоит клиента, не денег."""
    row = await pool.fetchrow(
        "SELECT COUNT(*) AS n FROM ai_reply_log WHERE owner_id=$1 AND reply = ''"
        f" AND created_at > NOW() - ($2 || ' days')::interval",
        int(owner_id), str(int(days)))
    return int(dict(row)["n"]) if row else 0


def _money(cents: int, code: str) -> str:
    return f"{cents / 100:,.0f}".replace(",", " ") + (f" {code}" if code else "")


def screen_text(rows: list[dict], money: dict[str, int], stock: int = 0,
                days: int = DAYS) -> str:
    """Экран «цена ошибки ИИ». Говорит, что это предотвращённое, а не потеря."""
    if not rows:
        return (f"<b>💸 Цена ошибки ИИ</b>\n\nЗа {days} дней проверки не "
                "останавливали ни одного ответа: продавец не называл цен мимо "
                "прайса и скидок сверх лимита.")
    L = ["<b>💸 Цена ошибки ИИ</b>", "",
         f"За {days} дней проверки остановили ответов: {len(rows)}."]
    if money:
        L.append("Эти ответы стоили бы "
                 + "; ".join(_money(v, k) for k, v in sorted(money.items()))
                 + " — и <b>не стоили</b>: ошибку поймали до клиента, деньги "
                   "остались у вас.")
    else:
        L.append("Посчитать в деньгах нечем: нет прайса или заказов, с чем "
                 "сравнивать. Ничего не выдумываю.")
    L.append("")
    for row in rows[:SHOW]:
        when = row["at"].strftime("%d.%m %H:%M") if row.get("at") else ""
        price = _money(row["cost"], row["currency"]) if row.get("cost") else "—"
        L.append(f"• {when} · {escape(row['kind'])} · {price} · "
                 f"{escape(row['fixed'])}")
    L.append("")
    if stock:
        L.append(f"Отдельно: {stock} раз клиент получил дежурную фразу вместо "
                 "ответа — модель молчала. Это стоит не денег, а клиента, и в "
                 "сумму выше не входит.")
    L.append("Здесь только <b>пойманные</b> ошибки. Сколько ошибок прошло мимо "
             "проверок, я не знаю и считать это не берусь.")
    return "\n".join(L)


async def report(pool, owner_id: int, days: int = DAYS) -> dict:
    rows = await mistakes(pool, int(owner_id), days)
    return {"rows": rows, "money": totals(rows),
            "stock": await stock_answers(pool, int(owner_id), days), "days": days}
