"""Изобретение №45 «Личный закупщик покупателя», первый слой.

Покупатель пишет «нужна зимняя резина R16» и дальше обходит продавцов сам:
спросить цену, подождать ответ, сравнить, вспомнить, кто что говорил. На это
уходит вечер, поэтому чаще берут у первого, кто ответил.

Здесь обход делает закупщик: он смотрит витрины, которые продавцы САМИ
опубликовали, собирает подходящие предложения и приносит лучшее со ссылкой.

Что здесь честно:

* смотрим **только опубликованные витрины** и только товары, помеченные «в
  наличии» с указанной ценой. Витрина не опубликована — её в обходе нет;
* **продавцам не уходит ничего о покупателе**: запрос никому не
  пересылается, обход идёт по уже открытым каталогам. Переписку с продавцом
  начинает сам покупатель, по ссылке;
* **совпадение по словам запроса**, а не по догадке: не нашлось — так и
  сказано, а не «вот похожее»;
* **цены сравниваются внутри одной валюты**. Разные валюты в одну кучу не
  складываются: сказано, что сравнить нельзя;
* **равные цены — обе**: выбирать между одинаковыми предложениями наугад
  закупщик не станет;
* видно, **сколько витрин обошли** и сколько из них ответило предложением —
  чтобы «нашёл одно» не выглядело как «обошёл весь рынок».
"""
from __future__ import annotations

import logging
import re
from html import escape
from typing import Optional

log = logging.getLogger(__name__)

MIN_WORD = 3
MAX_WORDS = 6
MAX_OFFERS = 20
SHOW = 5

_WORD = re.compile(r"[0-9a-zа-яёA-ZА-ЯЁ]{2,}")

_SQL = """
SELECT s.slug, p.company_name, COALESCE(p.city, '') AS city, b.username,
       pr.name, pr.description, pr.price_cents, pr.currency
  FROM crm_sites s
  JOIN bot_sales_personas p ON p.owner_id = s.owner_id
  JOIN bot_sales_products pr ON pr.owner_id = s.owner_id AND pr.persona_id = p.id
  LEFT JOIN managed_bots b ON b.bot_id = p.bot_id AND b.added_by = p.owner_id
       AND b.is_active AND b.deleted_at IS NULL
 WHERE s.published
   AND pr.is_active AND pr.in_stock AND pr.price_cents > 0
   AND (pr.name ILIKE ALL ($1::text[]) OR pr.description ILIKE ALL ($1::text[]))
 ORDER BY pr.price_cents
 LIMIT $2
"""

_SEEN_SQL = "SELECT COUNT(*)::int FROM crm_sites WHERE published"


def words_of(want: str) -> list[str]:
    """Значимые слова запроса. ЧИСТАЯ. Пусто — искать нечего."""
    found = _WORD.findall(str(want or "").lower().replace("ё", "е"))
    return [w for w in found if len(w) >= MIN_WORD or w.isdigit()][:MAX_WORDS]


def _patterns(words: list[str]) -> list[str]:
    return ["%" + w + "%" for w in words]


def link_of(username: Optional[str], slug: str) -> str:
    """Куда покупателю идти. ЧИСТАЯ."""
    u = str(username or "").lstrip("@")
    if re.fullmatch(r"[A-Za-z0-9_]{5,32}", u):
        return f"https://t.me/{u}?start=site"
    return f"/p/{slug}" if slug else ""


def best(offers: list[dict]) -> tuple[list[dict], str]:
    """Лучшее предложение и чем оно лучшее. ЧИСТАЯ.

    Валюты не смешиваются; при равной цене возвращаются все равные.
    """
    if not offers:
        return [], "предложений нет"
    money = {str(o.get("currency") or "") for o in offers}
    if len(money) > 1:
        return [], ("цены в разных валютах (" + ", ".join(sorted(money))
                    + ") — сравнить нельзя, выбор за вами")
    cheapest = min(int(o["price_cents"]) for o in offers)
    same = [o for o in offers if int(o["price_cents"]) == cheapest]
    if len(same) > 1:
        return same, f"{len(same)} предложения по одной цене — выбор за вами"
    return same, "самая низкая цена среди найденных"


async def shop_around(pool, want: str) -> dict:
    """Обойти опубликованные витрины. Ничего не пишем продавцам."""
    words = words_of(want)
    if not words:
        return {"words": [], "offers": [], "sites": 0}
    async with pool.acquire() as con:
        rows = await con.fetch(_SQL, _patterns(words), MAX_OFFERS)
        sites = await con.fetchval(_SEEN_SQL)
    offers = []
    for row in rows:
        data = dict(row)
        offers.append({
            "seller": str(data.get("company_name") or "")[:120],
            "city": str(data.get("city") or "")[:80],
            "name": str(data.get("name") or "")[:160],
            "price_cents": int(data.get("price_cents") or 0),
            "currency": str(data.get("currency") or "UAH")[:8],
            "link": link_of(data.get("username"), str(data.get("slug") or "")),
        })
    return {"words": words, "offers": offers, "sites": int(sites or 0)}


def report_text(want: str, found: dict) -> str:
    """Экран покупателя. ЧИСТАЯ."""
    head = "<b>Личный закупщик</b>\n\n"
    if not found.get("words"):
        return head + "Напишите, что нужно: «/buy зимняя резина R16». Гадать не буду."
    offers = found.get("offers") or []
    sites = int(found.get("sites") or 0)
    asked = f"Обошёл витрин: {sites}. Подошло предложений: {len(offers)}."
    if not offers:
        return (head + f"По словам «{escape(' '.join(found['words']))}» ничего не нашлось.\n"
                + asked + "\nПохожее подсовывать не буду: это не то, что вы просили.")
    picked, why = best(offers)
    lines = [head, asked, ""]
    for offer in offers[:SHOW]:
        mark = "⭐ " if offer in picked else ""
        money = f"{offer['price_cents'] // 100} {offer['currency']}"
        where = f", {escape(offer['city'])}" if offer["city"] else ""
        lines.append(f"{mark}<b>{escape(offer['name'])}</b> — {money}\n"
                     f"{escape(offer['seller'])}{where}\n{escape(offer['link'])}\n")
    lines.append(f"Выбор закупщика: {why}.")
    lines.append("Продавцам о вас не ушло ничего: писать им или нет — решаете вы, "
                 "по ссылке.")
    return "\n".join(lines)
