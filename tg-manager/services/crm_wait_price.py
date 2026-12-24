"""«Цена стала как просили» (план CRM, пункт 16 «Цена ожидания», первая версия).

Клиент пишет «дороговато, вот бы за 300» — реестр желаний (crm_wishes,
kind 'price', want_price) это запоминает. Когда владелец снижает цену
товара до этой суммы или ниже, утренний план говорит: столько-то клиентов
ждали этот товар дешевле, и они просили сообщить. Написать им — через
«Появилось» или самому; CRM клиентам ничего не отправляет.

Только желания с согласием «сообщите» (notify). Строка — пока цена
изменилась недавно (3 дня), чтобы не повторяться каждое утро. Без ИИ.
"""
from __future__ import annotations

from typing import Optional

from services.crm_presend import mentioned

RECENT_DAYS = 3

_WISHES_SQL = """
SELECT w.id, w.item, w.want_price, w.contact_id,
       COALESCE(NULLIF(TRIM(COALESCE(uc.first_name,'') || ' ' || COALESCE(uc.last_name,'')), ''),
                '@' || NULLIF(uc.username, ''), 'без имени') AS name
  FROM crm_wishes w
  JOIN unified_contacts uc ON uc.id = w.contact_id AND uc.owner_id = w.owner_id
 WHERE w.owner_id = $1 AND w.kind = 'price' AND w.status = 'open' AND w.notify
   AND w.want_price IS NOT NULL AND w.want_price > 0
 LIMIT 500
"""
_PRODUCTS_SQL = f"""
SELECT id, name, sku, price_cents FROM bot_sales_products
 WHERE owner_id = $1 AND is_active AND in_stock AND price_cents > 0
   AND updated_at > NOW() - INTERVAL '{RECENT_DAYS} days'
 LIMIT 500
"""


def matches(wishes: list[dict], products: list[dict]) -> list[dict]:
    """Желания, для которых недавно изменённая цена товара уже не выше
    желаемой. Совпадение товара — ровно одно, иначе пропускаем. ЧИСТАЯ."""
    out = []
    for w in wishes:
        hit = mentioned(str(w.get("item") or ""), products)
        if len(hit) != 1:
            continue
        price = int(hit[0]["price_cents"]) / 100
        try:
            want = float(w["want_price"])
        except (TypeError, ValueError):
            continue
        if price <= want:
            out.append({**w, "product": hit[0]["name"], "price": price})
    return out


def label(m: dict) -> str:
    """«Оля («свеча» ≤ 300)». Экранирует план. ЧИСТАЯ."""
    want = float(m["want_price"])
    return f"{m['name']} («{m['item']}» ≤ {want:g})"


async def for_owner(pool, owner_id: int) -> Optional[list[dict]]:
    products = [dict(r) for r in await pool.fetch(_PRODUCTS_SQL, int(owner_id))]
    if not products:
        return []
    wishes = [dict(r) for r in await pool.fetch(_WISHES_SQL, int(owner_id))]
    return matches(wishes, products)
