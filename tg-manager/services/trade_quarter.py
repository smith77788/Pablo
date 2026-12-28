"""Изобретение №50 «Торговый квартал», первый слой.

Маленький продавец теряет покупателя дважды: когда товара нет в наличии и
когда покупателю проще уйти на маркетплейс, чем искать соседа. Сосед при этом
стоит через дорогу и товар у него есть.

Здесь продавцы района или ниши собираются в квартал: когда товара нет, владелец
видит соседа по кварталу, у которого он есть, и может передать покупателя
одним сообщением.

Что здесь честно:

* **квартал — по своему решению**: пока владелец не вступил, его витрина в
  квартале не участвует и соседей он не видит;
* **покупатель не передаётся как контакт**. Передача — это ссылка на соседа,
  которую владелец отправляет покупателю; идти по ней или нет, решает сам
  покупатель. Ни телефона, ни переписки соседу не уходит;
* сосед предлагается, **только если товар у него в наличии и с ценой**;
* **проверенность — это факты**, а не звёзды: сколько в квартале и сколько
  подтверждённых заказов. Оценок и рейтингов я не выдумываю;
* **квартал ничего не берёт за передачу**: никакой комиссии здесь нет. Как
  договориться с соседом о деньгах — решение владельцев, а не программы;
* **себя соседом не предлагаем** и пустой квартал не выдаём за сеть: видно,
  сколько в квартале витрин.
"""
from __future__ import annotations

import logging
import re
from html import escape
from typing import Optional

log = logging.getLogger(__name__)

SETTING = "trade_quarter:%s"
NAME_MAX = 40
MAX_NEIGHBOURS = 5
_NAME = re.compile(r"^[0-9A-Za-zА-Яа-яЁё ,.\-]{3,40}$")

_MEMBERS_SQL = """
SELECT key, value FROM platform_settings WHERE key LIKE 'trade_quarter:%'
"""

# Товар соседа: только в наличии, с ценой и на опубликованной витрине.
_HAS_SQL = """
SELECT s.owner_id, s.slug, p.company_name, COALESCE(p.city, '') AS city, b.username,
       pr.name, pr.price_cents, pr.currency
  FROM crm_sites s
  JOIN bot_sales_personas p ON p.owner_id = s.owner_id
  JOIN bot_sales_products pr ON pr.owner_id = s.owner_id AND pr.persona_id = p.id
  LEFT JOIN managed_bots b ON b.bot_id = p.bot_id AND b.added_by = p.owner_id
       AND b.is_active AND b.deleted_at IS NULL
 WHERE s.published AND s.owner_id = ANY($1::bigint[])
   AND pr.is_active AND pr.in_stock AND pr.price_cents > 0
   AND (pr.name ILIKE ALL ($2::text[]) OR pr.description ILIKE ALL ($2::text[]))
 ORDER BY pr.price_cents
 LIMIT $3
"""

_TRUST_SQL = """
SELECT COUNT(*)::int AS orders FROM bot_sales_orders
 WHERE owner_id = $1 AND status IN ('confirmed', 'done')
"""


def valid_name(said: str) -> str:
    """Название квартала или пусто. ЧИСТАЯ: не придумываем за владельца."""
    raw = " ".join(str(said or "").split())[:NAME_MAX]
    return raw if _NAME.match(raw) else ""


async def quarter_of(pool, owner_id: int) -> str:
    """В каком квартале владелец. Пусто — ни в каком."""
    from database import db
    return str(await db.get_platform_setting(pool, SETTING % int(owner_id)) or "")


async def join(pool, owner_id: int, said: str) -> str:
    """Вступить в квартал. Возвращает название или пусто."""
    from database import db
    name = valid_name(said)
    if not name:
        return ""
    await db.set_platform_setting(pool, SETTING % int(owner_id), name)
    return name


async def leave(pool, owner_id: int) -> None:
    from database import db
    await db.set_platform_setting(pool, SETTING % int(owner_id), "")


def _owner_of_key(key: str) -> int:
    tail = str(key or "").rsplit(":", 1)[-1]
    return int(tail) if tail.isdigit() else 0


async def members(pool, quarter: str, without: int = 0) -> list[int]:
    """Кто ещё в этом квартале. Себя в соседи не берём."""
    name = valid_name(quarter)
    if not name:
        return []
    async with pool.acquire() as con:
        rows = await con.fetch(_MEMBERS_SQL)
    out = []
    for row in rows:
        data = dict(row)
        if str(data.get("value") or "") != name:
            continue
        owner = _owner_of_key(data.get("key"))
        if owner and owner != int(without):
            out.append(owner)
    return sorted(out)


def trust_text(orders: int, quarter: str) -> str:
    """Проверенность фактами. ЧИСТАЯ: ни звёзд, ни оценок."""
    if orders <= 0:
        return f"в квартале «{quarter}», подтверждённых заказов пока нет"
    return f"в квартале «{quarter}», подтверждённых заказов: {orders}"


async def neighbours_with(pool, owner_id: int, want: str) -> dict:
    """Соседи по кварталу, у которых товар есть. Покупателя никому не передаём."""
    from services import buyer_agent as ba

    quarter = await quarter_of(pool, owner_id)
    if not quarter:
        return {"quarter": "", "members": 0, "offers": []}
    mates = await members(pool, quarter, without=owner_id)
    words = ba.words_of(want)
    if not mates or not words:
        return {"quarter": quarter, "members": len(mates), "offers": []}
    async with pool.acquire() as con:
        rows = await con.fetch(_HAS_SQL, mates, ["%" + w + "%" for w in words],
                               MAX_NEIGHBOURS)
        found = []
        for row in rows:
            data = dict(row)
            orders = await con.fetchval(_TRUST_SQL, int(data["owner_id"]))
            found.append({
                "seller": str(data.get("company_name") or "")[:120],
                "city": str(data.get("city") or "")[:80],
                "name": str(data.get("name") or "")[:160],
                "price_cents": int(data.get("price_cents") or 0),
                "currency": str(data.get("currency") or "UAH")[:8],
                "link": ba.link_of(data.get("username"), str(data.get("slug") or "")),
                "trust": trust_text(int(orders or 0), quarter),
            })
    return {"quarter": quarter, "members": len(mates), "offers": found}


def hand_over_text(offer: dict) -> str:
    """Что владелец отправит покупателю. ЧИСТАЯ: только ссылка, без его данных."""
    money = f"{int(offer.get('price_cents') or 0) // 100} {offer.get('currency') or ''}".strip()
    return (f"Этого товара у нас сейчас нет, но он есть у соседа по кварталу: "
            f"{offer.get('name')} — {money}. {offer.get('seller')}. {offer.get('link')}")


def screen_text(quarter: str, found: Optional[dict] = None) -> str:
    """Экран владельца. ЧИСТАЯ."""
    head = "<b>Торговый квартал</b>\n\n"
    if not quarter:
        return (head + "Вы ни в каком квартале: витрина в нём не участвует и соседей "
                "не видно.\n\nВступить: /quarter Левый берег, шины\n\n"
                "Квартал ничего не берёт за передачу покупателя. Как делиться с "
                "соседом — ваше с ним решение, не моё.")
    lines = [head, f"Вы в квартале «{escape(quarter)}»."]
    if found is None:
        return "\n".join(lines + [
            "", "Чтобы найти соседа с товаром: /quarter есть резина R16",
            "Передача — это ссылка, которую вы отправляете покупателю. "
            "Ни телефона, ни переписки соседу не уходит.", "", "Выйти: /quarter выйти"])
    lines.append(f"Витрин в квартале, кроме вашей: {int(found.get('members') or 0)}.")
    offers = found.get("offers") or []
    if not offers:
        lines.append("\nУ соседей этого товара в наличии нет. Придумывать «похожее» "
                     "не буду.")
        return "\n".join(lines)
    lines.append("")
    for offer in offers:
        money = f"{offer['price_cents'] // 100} {offer['currency']}"
        lines.append(f"<b>{escape(offer['name'])}</b> — {money}\n"
                     f"{escape(offer['seller'])}, {escape(offer['trust'])}\n"
                     f"{escape(offer['link'])}\n")
    lines.append("Отправьте покупателю ссылку сами: идти по ней или нет — его решение. "
                 "Соседу о нём не уходит ничего.")
    return "\n".join(lines)
