"""Фото товара в ответе менеджера продаж.

Владелец кладёт ссылку на фото в карточку товара (attributes.photo). Когда
клиент спрашивает о товаре и менеджер в ответе его называет, после ответа
клиенту уходит фото с подписью «название — цена». Не больше двух фото за ход,
и только по товарам, о которых спросил сам клиент: перечисление всего прайса
в ответе не превращается в альбом.
"""
from __future__ import annotations

from urllib.parse import urlsplit

MAX_PER_TURN = 2
MAX_URL = 500


def clean_url(value) -> str:
    """Ссылка на фото или '' (только https с хостом). ЧИСТАЯ."""
    url = str(value or "").strip()
    if not url or len(url) > MAX_URL:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme != "https" or not parts.hostname or any(c.isspace() for c in url):
        return ""
    return url


def photo_of(product: dict) -> str:
    attrs = product.get("attributes") or {}
    if isinstance(attrs, str):
        import json
        try:
            attrs = json.loads(attrs or "{}")
        except ValueError:
            attrs = {}
    return clean_url(attrs.get("photo")) if isinstance(attrs, dict) else ""


def pick(products: list[dict], client_text: str, reply: str, fmt=None) -> list[dict]:
    """[{url, caption}] для товаров с фото, названных и клиентом, и в ответе. ЧИСТАЯ."""
    if not reply or not client_text:
        return []
    from services import sales_guard
    asked = {id(p) for p in sales_guard.mentioned_products(products, client_text)}
    out = []
    for p in sales_guard.mentioned_products(products, reply):
        url = photo_of(p)
        if id(p) not in asked or not url:
            continue
        price = fmt(p) if fmt else ""
        out.append({"url": url, "caption": str(p.get("name") or "") + (f" — {price}" if price else "")})
        if len(out) >= MAX_PER_TURN:
            break
    return out
