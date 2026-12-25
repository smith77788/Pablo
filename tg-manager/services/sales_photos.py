"""Фото товара в ответе менеджера продаж.

Владелец кладёт в карточку товара ссылку на фото (attributes.photo) или
загружает фото с устройства (attributes.photo = "upload", сам файл — в
bot_sales_product_photos; бот отправляет его в Telegram файлом). Когда
клиент спрашивает о товаре и менеджер в ответе его называет, после ответа
клиенту уходит фото с подписью «название — цена». Не больше двух фото за ход,
и только по товарам, о которых спросил сам клиент: перечисление всего прайса
в ответе не превращается в альбом.
"""
from __future__ import annotations

from urllib.parse import urlsplit

MAX_PER_TURN = 2
MAX_URL = 500
MAX_UPLOAD = 5 * 1024 * 1024
UPLOADED = "upload"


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


def sniff(data: bytes) -> str:
    """MIME фото по первым байтам: JPEG, PNG или WebP, иначе ''. ЧИСТАЯ."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def photo_of(product: dict) -> str:
    """Ссылка на фото, UPLOADED для загруженного файла или ''. ЧИСТАЯ."""
    attrs = product.get("attributes") or {}
    if isinstance(attrs, str):
        import json
        try:
            attrs = json.loads(attrs or "{}")
        except ValueError:
            attrs = {}
    if not isinstance(attrs, dict):
        return ""
    if attrs.get("photo") == UPLOADED:
        return UPLOADED
    return clean_url(attrs.get("photo"))


async def save_upload(pool, product_id: int, owner_id: int, data: bytes) -> str:
    """Сохранить загруженное фото товара владельца. '' — сохранено, иначе причина."""
    if len(data) > MAX_UPLOAD:
        return "Фото больше 5 МБ"
    mime = sniff(data)
    if not mime:
        return "Нужен снимок в формате JPEG, PNG или WebP"
    async with pool.acquire() as conn:
        async with conn.transaction():
            ok = await conn.fetchval(
                "UPDATE bot_sales_products SET attributes = attributes || "
                "jsonb_build_object('photo', $3::text), updated_at=now() "
                "WHERE id=$1 AND owner_id=$2 RETURNING id", int(product_id), int(owner_id), UPLOADED)
            if not ok:
                return "Товар не найден"
            await conn.execute(
                "INSERT INTO bot_sales_product_photos(product_id, owner_id, mime, data) "
                "VALUES($1,$2,$3,$4) ON CONFLICT (product_id) DO UPDATE SET "
                "mime=EXCLUDED.mime, data=EXCLUDED.data, updated_at=now()",
                int(product_id), int(owner_id), mime, data)
    return ""


async def load_upload(pool, product_id: int, owner_id: int | None = None) -> tuple[str, bytes] | None:
    """Read a stored photo only within the verified current product owner."""
    if (type(owner_id) is not int or owner_id <= 0
            or type(product_id) is not int or product_id <= 0):
        return None
    row = await pool.fetchrow(
        "SELECT ph.mime, ph.data FROM bot_sales_product_photos ph "
        "JOIN bot_sales_products p ON p.id=ph.product_id "
        "WHERE ph.product_id=$1 AND ph.owner_id=$2 AND p.owner_id=$2",
        product_id, owner_id)
    return (str(row["mime"]), bytes(row["data"])) if row else None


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
        item = {"caption": str(p.get("name") or "") + (f" — {price}" if price else "")}
        if url == UPLOADED:
            item["product_id"] = int(p.get("id") or 0)
        else:
            item["url"] = url
        out.append(item)
        if len(out) >= MAX_PER_TURN:
            break
    return out
