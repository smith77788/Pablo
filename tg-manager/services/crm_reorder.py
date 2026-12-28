"""Повтор одним словом: «как в прошлый раз» → тот же заказ на подтверждение.

ЗАЧЕМ. Постоянный клиент пишет боту-продавцу «как в прошлый раз», а бот
расспрашивал его заново, что он хочет. Здесь бот сам собирает прошлый заказ
по сегодняшнему каталогу и ценам и просит подтвердить его тем же способом,
что и любой заказ (номер телефона). Без ИИ: ни одного токена на такой ход.

ПРАВИЛА.
* Только если у клиента нет открытого заказа и есть прошлый не отменённый.
* Позиции — по названию из каталога: цена сегодняшняя, чего нет в наличии —
  не кладём и честно говорим, что этого сейчас нет.
* Заказ остаётся черновиком (status 'new'): оформляется, только когда клиент
  подтвердит его, прислав номер телефона, как в обычном заказе.
"""
from __future__ import annotations

import json
import re
from typing import Optional

_PHRASES = re.compile(
    r"как (в )?прошлый раз|как в прошлый|то же самое|тоже самое|то же,? что и в прошлый|"
    r"повтори(ть|те)? (мой )?(заказ|прошлый)|повтор заказа")

_LAST_SQL = """
SELECT items, currency, created_at FROM bot_sales_orders
 WHERE owner_id = $1 AND bot_id = $2 AND customer_chat_id = $3
   AND status NOT IN ('cancelled', 'new')
   AND jsonb_typeof(items) = 'array' AND jsonb_array_length(items) > 0
 ORDER BY created_at DESC LIMIT 1
"""

_OPEN_SQL = """
SELECT 1 FROM bot_sales_orders
 WHERE bot_id = $1 AND customer_chat_id = $2 AND status IN ('new', 'confirmed') AND paid_at IS NULL
   AND jsonb_typeof(items) = 'array' AND jsonb_array_length(items) > 0
 LIMIT 1
"""


def wants_repeat(text: Optional[str]) -> bool:
    """Клиент просит повторить прошлый заказ. ЧИСТАЯ."""
    return bool(_PHRASES.search(str(text or "").lower().replace("ё", "е")))


def rebuild(last_items: list, products: list[dict]) -> tuple[list[dict], list[str]]:
    """(позиции по сегодняшнему каталогу, чего нет). ЧИСТАЯ."""
    from services import sales_cart
    by_name = {str(p.get("name") or "").strip().lower(): p for p in products}
    items, missing = [], []
    for it in last_items or []:
        if not isinstance(it, dict) or not str(it.get("name") or "").strip():
            continue
        name = str(it["name"]).strip()
        p = by_name.get(str(it.get("product") or name).strip().lower())
        try:
            qty = max(1, min(99, int(it.get("qty") or 1)))
        except (TypeError, ValueError):
            qty = 1
        stock = p.get("stock_qty") if p else None
        if not p or not p.get("in_stock", True) or (stock is not None and int(stock) < qty):
            missing.append(name)
            continue
        if it.get("product"):
            # Прошлый раз брали вариант («Пицца (40 см)») — его и повторяем.
            v = sales_cart.pick_variant(p, name[len(str(it["product"])):])
            if not v:
                missing.append(name)
                continue
            items.append({"name": name, "qty": qty, "product": p["name"],
                          "price_cents": int(v.get("price_cents") or p.get("price_cents") or 0)})
            continue
        items.append({"name": p["name"], "qty": qty, "price_cents": int(p.get("price_cents") or 0)})
    return items, missing


def reply_text(items: list[dict], missing: list[str], total_text: str) -> str:
    """Ответ клиенту. ЧИСТАЯ."""
    if not items:
        return ("Из прошлого заказа сейчас ничего нет в наличии: " + ", ".join(missing)
                + ". Подскажу, чем заменить?")
    lines = ", ".join(f"{it['name']} ×{it['qty']}" for it in items)
    out = f"Собрали как в прошлый раз: {lines}" + (f" — {total_text}" if total_text else "") + "."
    if missing:
        out += " Сейчас нет: " + ", ".join(missing) + "."
    return out + " Чтобы подтвердить заказ, пришлите, пожалуйста, номер телефона."


async def last_order(pool, owner_id: int, bot_id: int, chat_id: int) -> Optional[list]:
    """Позиции прошлого заказа или None — повторять нечего / уже есть открытый."""
    if await pool.fetchval(_OPEN_SQL, int(bot_id), int(chat_id)):
        return None
    row = await pool.fetchrow(_LAST_SQL, int(owner_id), int(bot_id), int(chat_id))
    if not row:
        return None
    items = row["items"]
    if isinstance(items, str):
        items = json.loads(items or "[]")
    return items if isinstance(items, list) and items else None
