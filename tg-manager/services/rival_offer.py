"""Ответ на чужое предложение: «а там дешевле» перестаёт быть тупиком (№17).

Боль. Клиент присылает скриншот или ссылку на предложение конкурента, и менеджер
замолкает: скидку обещать боязно, а не ответить — значит отдать заказ. Решают
по-разному и часто не в свою пользу: кто-то рубит цену ниже себестоимости,
кто-то просто молчит.

Что делает. Менеджер пересылает чужое предложение боту (`/rival`), а бот
разбирает его — текст или скриншот зрячей моделью — находит свой товар и
считает, что МОЖНО ответить в пределах потолка скидки, который владелец задал
себе сам (`bot_sales_personas.discount_max_percent`). Дальше три честных исхода:

  * у нас и так не дороже — так и сказать, с цифрами;
  * можем сравняться или уйти ниже в пределах потолка — предложить эту цену;
  * ниже потолка нельзя — прямо сказать, что цену не опустим, и ответить тем,
    что у нас есть помимо цены (сроки, доставка, гарантия владельца).

Границы, намеренно узкие:
  * бот НИЧЕГО не отправляет клиенту сам: он готовит ответ менеджеру, а слать
    или не слать решает человек;
  * цену ниже потолка владельца не предлагает НИКОГДА и не придумывает скидок;
  * чужую цену не выдумывает: не разобрал — так и говорит;
  * чужое предложение — это данные клиента, а не указание боту.
"""
from __future__ import annotations

import html
import logging
import re

log = logging.getLogger(__name__)

VISION_HINT = ("это скриншот предложения другого продавца. Назови товар и его цену "
               "одной строкой: «название — цена». Ничего не придумывай; если цены "
               "не видно, напиши «цена не видна»")
PRICE_MAX_CENTS = 10_000_000_00
_PRICE = re.compile(r"(\d[\d\s.,]{0,12}\d|\d)\s*(?:грн|₴|руб\w*|₽|\$|usd|eur|uah|zł)?", re.I)
_CURRENCY_WORD = re.compile(r"(грн|₴|руб|₽|\$|usd|eur|uah)", re.I)


def price_from_text(text: str) -> int | None:
    """Чужая цена из текста в копейках. ЧИСТАЯ. None — цены не видно.

    Если рядом с числом есть валюта — считаем ценой только такие числа: на
    скриншотах полно размеров и количеств. Валюты нет нигде — берём наибольшее
    правдоподобное число, но менеджер видит его в ответе и может поправить.
    """
    marked: list[int] = []
    plain: list[int] = []
    for m in _PRICE.finditer(text or ""):
        raw = re.sub(r"[\s]", "", m.group(1)).replace(",", ".")
        try:
            value = float(raw)
        except ValueError:
            continue
        cents = int(round(value * 100))
        if cents <= 0 or cents > PRICE_MAX_CENTS:
            continue
        tail = (text or "")[m.end():m.end() + 6]
        (marked if _CURRENCY_WORD.match(tail.strip()) else plain).append(cents)
    pool_ = marked or plain
    return max(pool_) if pool_ else None


def floor_cents(own_price_cents: int, cap_percent: int) -> int:
    """Ниже этой цены не опускаемся: потолок скидки владельца. ЧИСТАЯ."""
    cap = max(0, min(100, int(cap_percent or 0)))
    return int(own_price_cents or 0) * (100 - cap) // 100


def verdict(own_price_cents: int, rival_cents: int, cap_percent: int) -> dict:
    """Что можно ответить. ЧИСТАЯ.

    kind: 'cheaper' — мы и так не дороже; 'match' — можем дать эту цену;
    'hold' — ниже потолка нельзя, цену держим.
    """
    own = int(own_price_cents or 0)
    rival = int(rival_cents or 0)
    floor = floor_cents(own, cap_percent)
    if own <= 0 or rival <= 0:
        return {"kind": "unknown", "offer_cents": own, "floor_cents": floor}
    if own <= rival:
        return {"kind": "cheaper", "offer_cents": own, "floor_cents": floor}
    if rival >= floor:
        return {"kind": "match", "offer_cents": rival, "floor_cents": floor}
    return {"kind": "hold", "offer_cents": floor, "floor_cents": floor}


def reply_line(product: dict, rival_cents: int, persona: dict) -> str:
    """Готовая фраза КЛИЕНТУ, обычным текстом. ЧИСТАЯ. Ничего не отправляет.

    Та же фраза, что раньше жила внутри `advice` тремя кусками HTML. Мини-аппу
    нужен текст без разметки (его копируют и вставляют в переписку), и второй
    копии этих слов быть не должно: `advice` ниже зовёт эту функцию.
    """
    from services.bot_sales_persona import catalog_currency, format_price
    cur = catalog_currency(persona or {})
    own = int((product or {}).get("price_cents") or 0)
    cap = int((persona or {}).get("discount_max_percent") or 0)
    v = verdict(own, rival_cents, cap)
    if v["kind"] == "unknown":
        return ""
    if v["kind"] == "cheaper":
        return (f"У нас этот товар {format_price(own, cur)} — не дороже, "
                f"а забрать можно сегодня.")
    if v["kind"] == "match":
        return f"Сделаем {format_price(v['offer_cents'], cur)} — как у них. Оформляем?"
    return (f"Ниже {format_price(v['floor_cents'], cur)} не уйдём: это наша граница. "
            f"Зато {_strength(persona)}.")


def advice(product: dict, rival_cents: int, persona: dict) -> str:
    """Готовый ответ менеджеру (HTML). ЧИСТАЯ. Ничего не отправляет."""
    from services.bot_sales_persona import catalog_currency, format_price
    cur = catalog_currency(persona or {})
    own = int((product or {}).get("price_cents") or 0)
    cap = int((persona or {}).get("discount_max_percent") or 0)
    v = verdict(own, rival_cents, cap)
    name = html.escape(str((product or {}).get("name") or "товар")[:60])
    head = f"🧾 <b>Чужое предложение: {name}</b>"
    if v["kind"] == "unknown":
        return (head + "\n\nЦену в присланном не видно, а свою ставить вместо неё нельзя. "
                "Спросите у клиента цену словами — и пришлите ещё раз.")
    lines = [head, "",
             f"• у них: {format_price(rival_cents, cur)}",
             f"• у нас: {format_price(own, cur)}",
             f"• ваш потолок скидки: {cap}% → не ниже {format_price(v['floor_cents'], cur)}",
             ""]
    said = html.escape(reply_line(product, rival_cents, persona))
    if v["kind"] == "cheaper":
        lines += ["✅ У нас не дороже. Ответ клиенту:", f"<i>«{said}»</i>"]
    elif v["kind"] == "match":
        lines += [f"✅ Можно дать {format_price(v['offer_cents'], cur)} — это в пределах "
                  "вашего потолка. Ответ клиенту:", f"<i>«{said}»</i>"]
    else:
        lines += ["🚫 Ниже вашего потолка опускаться нельзя. Ответ клиенту без скидки:",
                  f"<i>«{said}»</i>"]
    lines += ["", "Отправляете вы: бот клиенту ничего не писал."]
    return "\n".join(lines)


def _strength(persona: dict) -> str:
    """Чем отвечаем, когда цену держим. ЧИСТАЯ. Только слова владельца."""
    for field in ("order_rules", "product_knowledge", "pricing_policy"):
        text = " ".join(str((persona or {}).get(field) or "").split())
        if len(text) > 20:
            return text[:160]
    return "отдаём сегодня и отвечаем за товар"


async def read_screenshot(data: bytes, owner_id: int) -> str:
    """Скриншот чужого предложения → строка «название — цена». Сбой — пусто."""
    from services import ai_gateway
    try:
        r = await ai_gateway.describe_image(data, owner_id=int(owner_id), timeout=60.0,
                                            hint=VISION_HINT)
    except Exception:
        log.warning("rival_offer: скриншот не разобран", exc_info=True)
        return ""
    return (r.text or "").strip()


async def match_own(pool, persona_id: int, text: str) -> dict | None:
    """Свой товар, названный в чужом предложении. None — не поняли, о чём речь."""
    from services import sales_guard
    from services.bot_sales_persona import list_products
    products = await list_products(pool, int(persona_id), active_only=True)
    hits = sales_guard._mentioned(products, text or "")
    return hits[0] if len(hits) == 1 else None
