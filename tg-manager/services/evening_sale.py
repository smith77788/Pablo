"""Вечерняя распродажа остатков: списание превращается в выручку (изобретение №13).

Боль. У продавца скоропортящегося — еда, цветы, выпечка — к вечеру остаётся
товар, который завтра придётся списать. Скидку он поставить может, но о ней
некому узнать: витрина молчит, рассылать некому, а рассылать незнакомым нельзя.

Что делает. Сеть знает, кто именно сегодня искал это и не нашёл: у людей есть
поручения (services/buyer_errand). Вечером предложение со скидкой уходит ровно
этим людям — тем, кто сам просил найти. Скидка растёт к закрытию, но никогда не
выходит за потолок, который владелец задал себе сам
(`bot_sales_personas.discount_max_percent`). Нет потолка — нет и распродажи:
цену назначает владелец, а не мы.

Границы, намеренно узкие:
  * пишем ТОЛЬКО тем, у кого есть живое поручение под этот товар. Это не
    рассылка и не «предложение всем подписчикам»;
  * один человек — одно предложение по товару в сутки;
  * процент скидки никогда не превышает потолок владельца, и мы его не
    придумываем: он берётся из настроек магазина;
  * поручение при этом НЕ закрывается: человек ничего не обещал, он просто
    узнал о скидке. Закрыть поручение может только настоящая находка;
  * распродажа включается продавцом явно и работает только вечером.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timezone

log = logging.getLogger(__name__)

LAST_HOUR = 23
SWEEP_EVERY_S = 1800
BATCH = 200
MIN_PERCENT = 5


def percent_at(hour: int, from_hour: int, cap: int) -> int:
    """Скидка в этот час. ЧИСТАЯ. 0 — ещё рано или потолка нет.

    К закрытию скидка растёт равномерно от MIN_PERCENT до потолка владельца:
    чем ближе списание, тем выгоднее покупателю. Выше потолка не поднимаемся
    никогда — это решение владельца, а не наше.
    """
    cap = int(cap or 0)
    hour, from_hour = int(hour), int(from_hour)
    if cap <= 0 or hour < from_hour or from_hour > LAST_HOUR:
        return 0
    if cap <= MIN_PERCENT:
        return cap
    span = max(1, LAST_HOUR - from_hour)
    step = (cap - MIN_PERCENT) / span
    return min(cap, MIN_PERCENT + int(round(step * (hour - from_hour))))


def price_with(percent: int, price_cents: int) -> int:
    """Цена со скидкой в копейках. ЧИСТАЯ. Ниже потолка не опускаемся."""
    pct = max(0, min(100, int(percent or 0)))
    return int(price_cents or 0) * (100 - pct) // 100


def offer_text(product: dict, percent: int) -> str:
    """Предложение покупателю (HTML). ЧИСТАЯ."""
    from services.bot_sales_persona import format_price
    cur = product.get("currency") or "USD"
    was = int(product.get("price_cents") or 0)
    now = price_with(percent, was)
    name = html.escape(str(product.get("name") or "")[:60])
    shop = html.escape(str(product.get("shop") or product.get("bot_username") or "продавец")[:30])
    return ("🌙 <b>Вечерняя цена по вашему поручению</b>\n\n"
            f"• <b>{name}</b> — {format_price(now, cur)} "
            f"<s>{format_price(was, cur)}</s> (−{int(percent)}%)\n"
            f"  {shop}\n\n"
            "Это остаток сегодняшнего дня: завтра его уже не будет. "
            "Решение за вами — поручение остаётся в силе.")


def offer_buttons(product: dict) -> list[list[dict]]:
    """Кнопка к продавцу. ЧИСТАЯ."""
    user = str(product.get("bot_username") or "")
    if not user:
        return []
    return [[{"text": "Забрать сегодня",
              "url": f"https://t.me/{user}?start=net{int(product.get('id') or 0)}"}]]


# ── настройки продавца ──────────────────────────────────────────────────────

async def rule_of(pool, persona_id: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT persona_id, owner_id, enabled, from_hour FROM evening_sale_rules "
        " WHERE persona_id=$1", int(persona_id))
    return dict(row) if row else None


async def set_rule(pool, persona_id: int, owner_id: int, *, enabled: bool,
                   from_hour: int = 19) -> dict:
    hour = max(0, min(LAST_HOUR, int(from_hour)))
    row = await pool.fetchrow(
        """INSERT INTO evening_sale_rules(persona_id, owner_id, enabled, from_hour)
           VALUES($1,$2,$3,$4)
           ON CONFLICT (persona_id) DO UPDATE SET enabled=$3, from_hour=$4, updated_at=now()
           RETURNING persona_id, owner_id, enabled, from_hour""",
        int(persona_id), int(owner_id), bool(enabled), hour)
    return dict(row)


async def stats(pool, persona_id: int, owner_id: int, days: int = 7) -> dict:
    """Сколько предложений уже ушло и скольким людям. Только чтение.

    Журнал `evening_sale_offers` владельцу не показывали нигде: он включал
    распродажу и не знал, ушло ли хоть одно предложение. Своего owner_id у
    журнала нет — он привязан к товару, поэтому владелец проверяется через
    товар и персону, а не после чтения.
    """
    row = await pool.fetchrow(
        """SELECT COUNT(*) AS offers,
                  COUNT(DISTINCT o.buyer_chat_id) AS people,
                  COUNT(*) FILTER (WHERE o.day = (now() AT TIME ZONE 'UTC')::date)
                      AS today,
                  MAX(o.percent) AS best
             FROM evening_sale_offers o
             JOIN bot_sales_products pr ON pr.id = o.product_id
             JOIN bot_sales_personas p ON p.id = pr.persona_id
            WHERE pr.persona_id=$1 AND p.owner_id=$2
              AND o.day > (now() AT TIME ZONE 'UTC')::date - $3::int""",
        int(persona_id), int(owner_id), int(max(1, days)))
    d = dict(row or {})
    return {
        "offers": int(d.get("offers") or 0),
        "people": int(d.get("people") or 0),
        "today": int(d.get("today") or 0),
        "best_percent": int(d.get("best") or 0),
        "days": int(max(1, days)),
    }


async def active_shops(pool, hour: int, limit: int = BATCH) -> list[dict]:
    """Магазины, у которых распродажа включена, час настал и потолок задан."""
    rows = await pool.fetch(
        """SELECT r.persona_id, r.owner_id, r.from_hour, p.discount_max_percent AS cap,
                  p.bot_id
             FROM evening_sale_rules r
             JOIN bot_sales_personas p ON p.id = r.persona_id AND p.is_active
            WHERE r.enabled AND $1 >= r.from_hour AND p.discount_max_percent > 0
            LIMIT $2""", int(hour), int(limit))
    return [dict(r) for r in rows]


async def leftovers(pool, persona_id: int, limit: int = 20) -> list[dict]:
    """Что у магазина осталось на продаже сегодня."""
    rows = await pool.fetch(
        """SELECT pr.id, pr.name, pr.description, pr.price_cents, pr.currency,
                  COALESCE(NULLIF(p.name,''), b.first_name) AS shop, b.username AS bot_username
             FROM bot_sales_products pr
             JOIN bot_sales_personas p ON p.id = pr.persona_id
             JOIN managed_bots b ON b.bot_id = p.bot_id AND b.is_active
                  AND COALESCE(b.username,'') <> ''
            WHERE pr.persona_id=$1 AND pr.is_active AND pr.in_stock
            ORDER BY pr.id LIMIT $2""", int(persona_id), int(limit))
    return [dict(r) for r in rows]


async def waiting_for(pool, product: dict, limit: int = 50) -> list[int]:
    """Кто сам просил найти такое: живые поручения под этот товар.

    Совпадение считается по тем же словам, что и обычный поиск, и только по
    живым поручениям — никаких «похожих клиентов» и никаких подписчиков.
    """
    from services import net_search
    words = [net_search.stem(w) for w in
             net_search.parse(f"{product.get('name') or ''} {product.get('description') or ''}")
             .get("words", [])]
    if not words:
        return []
    pats = ["%" + w + "%" for w in words]
    rows = await pool.fetch(
        """SELECT DISTINCT buyer_chat_id FROM buyer_errands
            WHERE status='active'
              AND EXISTS (SELECT 1 FROM unnest($1::text[]) w WHERE lower(query_text) LIKE w)
            LIMIT $2""", pats, int(limit))
    return [int(r["buyer_chat_id"]) for r in rows]


async def already_offered(pool, product_id: int, buyer_chat_id: int) -> bool:
    return bool(await pool.fetchval(
        """SELECT 1 FROM evening_sale_offers
            WHERE product_id=$1 AND buyer_chat_id=$2
              AND day=(now() AT TIME ZONE 'UTC')::date""",
        int(product_id), int(buyer_chat_id)))


async def remember_offer(pool, product_id: int, buyer_chat_id: int, percent: int) -> bool:
    row = await pool.fetchrow(
        """INSERT INTO evening_sale_offers(product_id, buyer_chat_id, percent)
           VALUES($1,$2,$3) ON CONFLICT DO NOTHING RETURNING id""",
        int(product_id), int(buyer_chat_id), int(percent))
    return row is not None


async def sweep(pool, http, token: str = "", *, now: datetime | None = None) -> dict:
    """Вечерний обход: предложить остатки тем, кто их сам искал."""
    from services import bot_api
    moment = now or datetime.now(timezone.utc)
    hour = moment.hour
    shops = await active_shops(pool, hour)
    sent = 0
    for shop in shops:
        pct = percent_at(hour, int(shop["from_hour"]), int(shop["cap"]))
        if pct <= 0:
            continue
        who = token
        try:
            from services.token_vault import decrypt_token
            raw = await pool.fetchval(
                "SELECT token FROM managed_bots WHERE bot_id=$1 AND is_active",
                shop.get("bot_id"))
            who = (decrypt_token(raw) if raw else "") or token
        except Exception:
            log.debug("evening_sale: токен не прочитался persona=%s", shop["persona_id"],
                      exc_info=True)
        if not who:
            continue
        for product in await leftovers(pool, int(shop["persona_id"])):
            for buyer in await waiting_for(pool, product):
                if await already_offered(pool, int(product["id"]), buyer):
                    continue
                if not await remember_offer(pool, int(product["id"]), buyer, pct):
                    continue
                try:
                    ok, _ = await bot_api.send_message(
                        http, who, buyer, offer_text(product, pct),
                        reply_markup=({"inline_keyboard": offer_buttons(product)}
                                      if offer_buttons(product) else None))
                except Exception:
                    log.debug("evening_sale: предложение не ушло chat=%s", buyer,
                              exc_info=True)
                    ok = False
                if ok:
                    sent += 1
    return {"shops": len(shops), "sent": sent, "hour": hour}


async def run(pool, bot=None) -> None:
    """Фоновый вечерний обход остатков."""
    import asyncio

    import aiohttp
    log.info("evening_sale: starting")
    token = str(getattr(bot, "token", "") or "")
    session = None
    try:
        while True:
            try:
                if session is None:
                    session = aiohttp.ClientSession()
                await sweep(pool, session, token)
            except Exception:
                log.exception("evening_sale: обход не удался")
            await asyncio.sleep(SWEEP_EVERY_S)
    finally:
        if session is not None:
            await session.close()
