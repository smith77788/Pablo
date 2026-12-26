"""Изобретение №44 «Каталог для чужих ИИ-ассистентов».

Покупатель всё чаще спрашивает товар не в поиске, а у своего ассистента, и тот
читает сайты, написанные для глаз: картинки, баннеры, «уточняйте цену». Поэтому
товар маленького продавца ассистент не находит, а если находит — врёт о цене.

Здесь у каждой УЖЕ ОПУБЛИКОВАННОЙ владельцем витрины появляется машинный
каталог: ассистент читает его и приводит покупателя готовым.

Что здесь честно:

* отдаётся **только то, что владелец сам опубликовал** (`/site`). Не
  опубликовано — 404, и ни одного товара наружу;
* **ни одного данного о клиентах**: товары, цены, город и ссылка на бота — и
  больше ничего. Ни контактов, ни переписок, ни заказов;
* **цена как внесена**, в своей валюте. Ничего не пересчитывается и не
  округляется, «от» не придумывается;
* **чего нет в наличии — так и помечено**, а не спрятано;
* **заказ чужой ассистент не оформляет**. Он получает ссылку, по которой
  покупатель подтверждает заказ сам, в Telegram. Деньги и заказ — решение
  человека, а не чужой программы;
* ассистенту прямо сказано, чего в каталоге нет: сроков доставки, скидок и
  обещаний, которых владелец не вносил. Придумывать их — ложь о чужом
  магазине.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

log = logging.getLogger(__name__)

MAX_ITEMS = 200
CACHE_S = 300
_SLUG = re.compile(r"^[a-z0-9]{6,16}$")

# Чего в каталоге нет: сказано прямо, чтобы ассистент не досочинил.
NOT_HERE = ("сроки доставки", "скидки", "рассрочка", "гарантия", "наличие на завтра")


def price_of(product: dict) -> Optional[dict]:
    """Цена как внесена. ЧИСТАЯ. Нет цены — None, а не ноль."""
    cents = product.get("price_cents")
    if cents is None or int(cents) <= 0:
        return None
    return {"amount": int(cents) / 100, "currency": str(product.get("currency") or "UAH")[:8]}


def item_of(product: dict) -> dict:
    """Один товар для чужого ассистента. ЧИСТАЯ."""
    return {
        "name": str(product.get("name") or "")[:200],
        "description": str(product.get("description") or "")[:600],
        "price": price_of(product),
        "in_stock": bool(product.get("in_stock")),
    }


def catalog_of(page: dict, order_url: Optional[str]) -> dict:
    """Машинный каталог витрины. ЧИСТАЯ: только то, что на странице."""
    items = [item_of(dict(p)) for p in (page.get("products") or [])][:MAX_ITEMS]
    return {
        "schema": "infragram.catalog.v1",
        "seller": {
            "name": str(page.get("company_name") or "")[:200],
            "about": str(page.get("company_about") or "")[:600],
            "city": str(page.get("city") or "")[:80],
        },
        "items": items,
        "order": {
            "how": "Покупатель подтверждает заказ сам, в Telegram, по ссылке ниже.",
            "url": order_url or "",
            "assistant_may_order": False,
        },
        "not_in_catalog": list(NOT_HERE),
        "note": ("Здесь только то, что продавец внёс сам. Чего здесь нет — того не "
                 "сообщайте покупателю как факт."),
    }


def manifest_of(base: str, slug: str, page: dict) -> dict:
    """Визитка каталога для ассистента. ЧИСТАЯ."""
    root = f"{base.rstrip('/')}/ai/{slug}"
    return {
        "schema": "infragram.manifest.v1",
        "name": str(page.get("company_name") or "")[:200],
        "catalog_url": f"{root}/catalog.json",
        "human_page": f"{base.rstrip('/')}/p/{slug}",
        "read_only": True,
        "contains_customer_data": False,
    }


async def page_of(pool, slug: str) -> Optional[dict]:
    """Опубликованная витрина по адресу или None. Не опубликовано — None."""
    from services import crm_site

    if not _SLUG.match(str(slug or "")):
        return None
    owner = await pool.fetchval(crm_site._BY_SLUG_SQL, slug)
    if not owner:
        return None
    return await crm_site.gather(pool, int(owner))


def setup_routes(app, pool) -> None:
    """GET /ai/{slug}/catalog.json и /ai/{slug}/manifest.json: только опубликованное."""
    from aiohttp import web

    async def _page(slug: str):
        try:
            return await page_of(pool, slug)
        except Exception:
            log.exception("ai_catalog: витрина %s", slug)
            return False

    async def catalog(request):
        page = await _page(request.match_info.get("slug", ""))
        if page is False:
            return web.json_response({"error": "temporarily_unavailable"}, status=503)
        if not page:
            return web.json_response({"error": "not_found"}, status=404)
        data = catalog_of(page, page.get("contact_url") or "")
        return web.json_response(data, headers={"Cache-Control": f"public, max-age={CACHE_S}"})

    async def manifest(request):
        slug = request.match_info.get("slug", "")
        page = await _page(slug)
        if page is False:
            return web.json_response({"error": "temporarily_unavailable"}, status=503)
        if not page:
            return web.json_response({"error": "not_found"}, status=404)
        base = str(request.url.origin())
        return web.json_response(manifest_of(base, slug, page),
                                 headers={"Cache-Control": f"public, max-age={CACHE_S}"})

    app.router.add_get("/ai/{slug}/catalog.json", catalog)
    app.router.add_get("/ai/{slug}/manifest.json", manifest)
