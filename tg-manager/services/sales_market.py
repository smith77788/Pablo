"""Общая карта спроса: рынок, который сам себя достраивает.

ЗАЧЕМ. Спрос, который не закрыл ни один магазин, — это готовый бизнес, который
ещё никто не открыл. Одна точка видит только свои несостоявшиеся просьбы
(services/sales_demand). Здесь просьбы всех участников одного города
складываются: «гречневый хлеб — 37 человек, 4 магазина не смогли продать, до 80
грн». Участник видит, чего не хватает рынку его города, и кто на Infragram это
уже продаёт; поставщик — что у него ищут.

ПРИВАТНОСТЬ. Участие включает владелец, карту видят только участники. Наружу
идут только обезличенные итоги: товар, число людей, число магазинов, средняя
названная цена. Группа показывается, только когда в ней не меньше MIN_SHOPS
разных магазинов и MIN_PEOPLE людей, — по ней нельзя узнать спрос одного
магазина. Покупатели и переписки не видны никому, кроме их владельца.
Магазин-поставщик показывается, только если его владелец сам участвует.
Без ИИ: правила и SQL.
"""
from __future__ import annotations

import logging

from services import sales_demand

log = logging.getLogger(__name__)

MIN_SHOPS = 3
MIN_PEOPLE = 5
DAYS = 30
MAX_GROUPS = 20

_GROUPS_SQL = """
SELECT d.norm, (array_agg(d.phrase ORDER BY d.created_at DESC))[1] AS phrase,
       count(DISTINCT (d.owner_id, d.chat_id)) AS people,
       count(DISTINCT d.owner_id) AS shops,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY d.price_cents) AS price_cents
  FROM bot_sales_demand d
  JOIN bot_sales_personas p ON p.id = d.persona_id AND p.share_demand
 WHERE lower(p.city) = lower($1) AND d.created_at > now() - make_interval(days => $2)
 GROUP BY d.norm
HAVING count(DISTINCT d.owner_id) >= $3 AND count(DISTINCT (d.owner_id, d.chat_id)) >= $4
 ORDER BY count(DISTINCT (d.owner_id, d.chat_id)) DESC LIMIT $5
"""

_SUPPLY_SQL = """
SELECT pr.name, p.owner_id, p.name AS shop, mb.username AS bot
  FROM bot_sales_products pr
  JOIN bot_sales_personas p ON p.id = pr.persona_id AND p.share_demand AND p.is_active
  JOIN managed_bots mb ON mb.bot_id = p.bot_id AND mb.is_active
 WHERE lower(p.city) = lower($1) AND pr.is_active
 ORDER BY pr.id LIMIT 5000
"""


def clean_city(city: str) -> str:
    c = " ".join((city or "").split())[:60]
    return c[:1].upper() + c[1:] if c else ""


def attach_supply(groups: list[dict], supply: list[dict], owner_id: int) -> list[dict]:
    """К каждой группе спроса — кто её уже закрывает и продаёт ли сам владелец. ЧИСТАЯ."""
    out = []
    for g in groups:
        want = sales_demand._stems(g["phrase"])
        sellers, mine, seen = [], False, set()
        for s in supply:
            if not (want & sales_demand._stems(s["name"])):
                continue
            if int(s["owner_id"]) == int(owner_id):
                mine = True
                continue
            key = (s["shop"], s["bot"])
            if key not in seen and len(sellers) < 3:
                seen.add(key)
                sellers.append({"shop": s["shop"], "bot": s["bot"] or ""})
        out.append({**g, "you_sell": mine, "sellers": sellers})
    return out


async def state(pool, owner_id: int) -> dict:
    row = await pool.fetchrow(
        "SELECT bool_or(share_demand) AS on, max(city) AS city FROM bot_sales_personas "
        "WHERE owner_id=$1", int(owner_id))
    return {"on": bool(row and row["on"]), "city": (row and row["city"]) or ""}


async def set_share(pool, owner_id: int, on: bool, city: str) -> dict:
    c = clean_city(city)
    if on and not c:
        raise ValueError("Укажите город: карта спроса собирается по городу")
    await pool.execute(
        "UPDATE bot_sales_personas SET share_demand=$2, city=CASE WHEN $3 = '' THEN city ELSE $3 END "
        "WHERE owner_id=$1", int(owner_id), bool(on), c)
    return await state(pool, owner_id)


async def market(pool, owner_id: int) -> dict:
    st = await state(pool, owner_id)
    if not st["on"] or not st["city"]:
        return {**st, "groups": []}
    rows = await pool.fetch(_GROUPS_SQL, st["city"], DAYS, MIN_SHOPS, MIN_PEOPLE, MAX_GROUPS)
    groups = [{"phrase": r["phrase"], "people": int(r["people"]), "shops": int(r["shops"]),
               "price_cents": int(r["price_cents"]) if r["price_cents"] else None} for r in rows]
    supply = [dict(r) for r in await pool.fetch(_SUPPLY_SQL, st["city"])] if groups else []
    return {**st, "groups": attach_supply(groups, supply, owner_id),
            "min_shops": MIN_SHOPS, "days": DAYS}
