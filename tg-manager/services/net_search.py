"""Покупки из любого чата: гостевой режим главного бота Infragram.

ЗАЧЕМ. Покупатель не ищет магазин — он спрашивает в чате друзей, в группе
района, в рабочем чате. С Bot API 10.0 бот отвечает там, где он не состоит:
человек пишет «@бот пуховик до 5000 Киев», и в тот же чат приходят предложения
продавцов сети с кнопкой написать продавцу. Каждый чат Telegram становится
входом в Infragram, а продавцы получают покупателей без рекламы.

КТО ПОКАЗЫВАЕТСЯ. Только продавцы, которые сами включили показ товаров в поиске
(seller_public.in_search), только активные товары в наличии и только у менеджера
с назначенным ботом: кнопка ведёт в его бота. Без ИИ: слова и SQL.
"""
from __future__ import annotations

import html
import re

LIMIT = 5
_PRICE = re.compile(r"\b(?:до|не\s+дороже|<=?)\s*(\d[\d\s]{0,9})", re.I)
_MENTION = re.compile(r"@\w+")
_WORD = re.compile(r"[a-zа-яёіїєґ0-9]{3,}", re.I)
_COMPARE = ("сравни", "сравнить", "сравнение", "compare")
_STOP = {"сравни", "сравнить", "сравнение", "compare", "для", "или", "как", "что", "где", "есть", "нужен", "нужна", "нужно", "нужны",
         "хочу", "купить", "куплю", "ищу", "подскажите", "посоветуйте", "кто", "продаёт",
         "продает", "грн", "руб", "рублей", "гривен", "usd", "eur", "цена", "недорого"}


def parse(text: str) -> dict:
    """Запрос из чата → {words, max_price}. ЧИСТАЯ."""
    t = _MENTION.sub(" ", text or "")
    max_price = None
    m = _PRICE.search(t)
    if m:
        try:
            max_price = int(re.sub(r"\s", "", m.group(1)))
        except ValueError:
            max_price = None
        t = t[:m.start()] + " " + t[m.end():]
    words = []
    for w in _WORD.findall(t.lower()):
        if w in _STOP or w.isdigit() or w in words:
            continue
        words.append(w)
    return {"words": words[:6], "max_price": max_price}


def stem(word: str) -> str:
    """Грубая основа русского слова для поиска «пуховик/пуховики». ЧИСТАЯ."""
    return word[:-2] if len(word) > 6 else word[:-1] if len(word) > 4 else word


def render(query: dict, items: list[dict], bot_username: str) -> tuple[str, list[list[dict]]]:
    """Текст для чата и кнопки. ЧИСТАЯ."""
    from services.bot_sales_persona import format_price
    asked = " ".join(query["words"]) or "товар"
    if not items:
        # Пустой ответ — это не конец: человек оставляет поручение и уходит,
        # а сеть ищет за него (services/buyer_errand, изобретение №4).
        text = (f"🔎 Пока в сети Infragram никто не продаёт «{html.escape(asked)}».\n"
                "Оставьте поручение — найдётся, напишу вам сам: "
                f"t.me/{bot_username}?start=errand\n"
                "Продаёте такое? Подключите менеджера продаж: "
                f"t.me/{bot_username}?start=seller")
        return text, []
    lines = [f"🛍 <b>{html.escape(asked)}</b> в сети Infragram:", ""]
    rows: list[list[dict]] = []
    for it in items:
        price = format_price(int(it["price_cents"] or 0), it.get("currency") or "USD")
        shop = it.get("shop") or it.get("bot_username") or "магазин"
        city = f", {html.escape(it['city'])}" if it.get("city") else ""
        lines.append(f"• <b>{html.escape(it['name'][:60])}</b> — {price} "
                     f"({html.escape(shop[:30])}{city})")
        rows.append([{"text": f"Написать: {shop[:24]}",
                      "url": f"https://t.me/{it['bot_username']}?start=net{it['id']}"}])
    lines += ["", "Продавцы сами подключили показ в поиске Infragram."]
    return "\n".join(lines), rows


async def search(pool, query: dict, limit: int = LIMIT) -> list[dict]:
    words = [stem(w) for w in query["words"]]
    if not words:
        return []
    pats = ["%" + w + "%" for w in words]
    rows = await pool.fetch(
        "SELECT pr.id, pr.owner_id, pr.name, pr.price_cents, pr.currency, p.city, "
        "  COALESCE(NULLIF(p.name, ''), mb.first_name) AS shop, mb.username AS bot_username, "
        "  (SELECT count(*) FROM unnest($1::text[]) w "
        "   WHERE lower(pr.name || ' ' || pr.description) LIKE w "
        "      OR lower(p.city) LIKE w) AS score "
        "FROM bot_sales_products pr "
        "JOIN bot_sales_personas p ON p.id = pr.persona_id "
        "JOIN seller_public s ON s.owner_id = pr.owner_id AND s.in_search "
        "JOIN managed_bots mb ON mb.bot_id = p.bot_id AND mb.is_active "
        "  AND COALESCE(mb.username, '') <> '' "
        "WHERE pr.is_active AND pr.in_stock "
        "  AND EXISTS (SELECT 1 FROM unnest($1::text[]) w "
        "              WHERE lower(pr.name || ' ' || pr.description) LIKE w "
        "                AND lower(p.city) NOT LIKE w) "
        "  AND ($2::bigint IS NULL OR pr.price_cents <= $2 * 100) "
        "ORDER BY score DESC, pr.price_cents ASC LIMIT $3",
        pats, query.get("max_price"), int(limit))
    out, seen = [], set()
    for r in rows:
        d = dict(r)
        key = (d["bot_username"], d["name"].lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


async def in_search(pool, owner_id: int) -> bool:
    return bool(await pool.fetchval(
        "SELECT in_search FROM seller_public WHERE owner_id=$1", int(owner_id)))


async def set_in_search(pool, owner_id: int, on: bool) -> None:
    await pool.execute(
        "INSERT INTO seller_public(owner_id, in_search, updated_at) VALUES($1,$2,now()) "
        "ON CONFLICT (owner_id) DO UPDATE SET in_search=$2, updated_at=now()",
        int(owner_id), bool(on))


def wants_compare(text: str) -> bool:
    """Запрос начинается со «сравни»: одна карточка-сравнение вместо списка. ЧИСТАЯ."""
    t = _MENTION.sub(" ", text or "").strip().lower()
    return t.startswith(_COMPARE)


def compare_text(query: dict, items: list[dict], proven: dict[int, int]) -> str:
    """Сравнение предложений сети в одном сообщении (HTML). ЧИСТАЯ.

    proven: owner_id → выполненных заказов за полгода у продавцов, открывших историю."""
    from services.bot_sales_persona import format_price
    asked = " ".join(query["words"]) or "товар"
    if not items:
        return f"🔎 Сравнивать пока нечего: «{html.escape(asked)}» в сети Infragram не продают."
    ranked = sorted(items, key=lambda it: int(it.get("price_cents") or 0))
    cheapest = int(ranked[0].get("price_cents") or 0)
    lines = [f"📊 <b>Сравнение: {html.escape(asked)}</b>", ""]
    for i, it in enumerate(ranked, 1):
        cents = int(it.get("price_cents") or 0)
        price = format_price(cents, it.get("currency") or "USD")
        shop = html.escape(str(it.get("shop") or it.get("bot_username") or "магазин")[:30])
        city = f", {html.escape(it['city'])}" if it.get("city") else ""
        trust = proven.get(int(it.get("owner_id") or 0))
        mark = f" · ✅ {trust} выполненных заказов" if trust else " · история не открыта"
        cheap = " · дешевле всех" if i == 1 and len(ranked) > 1 and cents < int(
            ranked[1].get("price_cents") or 0) else ""
        diff = ""
        if i > 1 and cheapest and cents > cheapest:
            diff = f" · +{round((cents - cheapest) * 100 / cheapest)}%"
        lines.append(f"{i}. <b>{html.escape(it['name'][:50])}</b> — {price}{cheap}{diff}\n"
                     f"   {shop}{city}{mark}")
    lines += ["", "«История открыта» значит, что продавец сам показал число выполненных "
                  "заказов в Infragram."]
    return "\n".join(lines)


async def proven_counts(pool, owner_ids: list[int]) -> dict[int, int]:
    """Выполненные заказы за полгода у продавцов, открывших историю (seller_check)."""
    if not owner_ids:
        return {}
    rows = await pool.fetch(
        "SELECT o.owner_id, count(*) AS n FROM bot_sales_orders o "
        "JOIN seller_public s ON s.owner_id=o.owner_id AND s.published "
        "WHERE o.owner_id = ANY($1::bigint[]) AND o.status='done' "
        "AND o.created_at > now() - interval '180 days' GROUP BY o.owner_id",
        list({int(x) for x in owner_ids}))
    return {int(r["owner_id"]): int(r["n"]) for r in rows}


async def inline_results(pool, text: str, limit: int = LIMIT) -> list:
    """Те же предложения сети как inline-результаты: «@бот пуховик до 5000» в начале
    сообщения в любом чате. Работает без гостевого режима."""
    query = parse(text)
    if not query["words"]:
        return []
    items = await search(pool, query, limit)
    from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                               InlineQueryResultArticle, InputTextMessageContent)
    if wants_compare(text) and items:
        proven = await proven_counts(pool, [it.get("owner_id") or 0 for it in items])
        _t, rows = render(query, sorted(items, key=lambda it: int(it.get("price_cents") or 0)), "")
        return [InlineQueryResultArticle(
            id="netcmp", title=f"📊 Сравнить {len(items)} предложений сети",
            description="Цена, разница в процентах, проверенность продавца",
            input_message_content=InputTextMessageContent(
                message_text=compare_text(query, items, proven), parse_mode="HTML"),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=b["text"], url=b["url"]) for b in row]
                for row in rows]))]
    from services.bot_sales_persona import format_price
    out = []
    for it in items:
        text_one, rows = render(query, [it], "")
        price = format_price(int(it["price_cents"] or 0), it.get("currency") or "USD")
        shop = it.get("shop") or it.get("bot_username") or "магазин"
        out.append(InlineQueryResultArticle(
            id=f"net{it['id']}", title=f"🛍 {it['name'][:50]} — {price}",
            description=f"{shop}{', ' + it['city'] if it.get('city') else ''} · сеть Infragram",
            input_message_content=InputTextMessageContent(message_text=text_one,
                                                          parse_mode="HTML"),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=b["text"], url=b["url"]) for b in row]
                for row in rows])))
    return out
