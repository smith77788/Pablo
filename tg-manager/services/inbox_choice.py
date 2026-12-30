"""Что сделать с присланным: бот предлагает выбор, а не решает сам.

ЗАЧЕМ. Боту присылают одно и то же для разных целей. @канал может быть своим
каналом для разбора, чужим, у которого надо узнать дату создания, или
источником товаров для магазина. Раньше бот угадывал: @канал сразу уходил в
разбор, пересланное объявление — в проверку перед оплатой, а брошенный шаг
магазина забирал любое сообщение. Владелец (29.12.2026): «пользователь
присылает ссылку на канал, и бот спрашивает, что сделать: проверить дату
создания, создать магазин и другие полезные вещи».

Здесь чистые правила: что за материал прислан и какие действия к нему
подходят. Сами действия — прежние: services/channel_checkup,
services/registration_checker, services/pay_check, services/sales_shop.
Шаг, который явно ждёт ввода (нажали «Открыть магазин» и прислали ссылку),
сюда не попадает: там ответ идёт прямо в шаг.
"""
from __future__ import annotations

TEXT_CAP = 4000

CHECKUP, REGDATE, PAYCHECK, SHOP_CHANNEL, SHOP_PRICE = "ck", "rd", "pc", "sh", "sp"
LABELS = {
    CHECKUP: "🔎 Разобрать канал и написать 3 поста",
    REGDATE: "📅 Узнать дату создания",
    PAYCHECK: "🛡 Проверить перед оплатой",
    SHOP_CHANNEL: "🏪 Открыть магазин по этому каналу",
    SHOP_PRICE: "🏪 Открыть магазин по этому прайсу",
}


def channel_in(text: str) -> str | None:
    """Сообщение целиком — @имя канала или ссылка на него → имя. ЧИСТАЯ."""
    from services.sales_shop import channel_of
    return channel_of(text or "")


def looks_like_price(text: str) -> bool:
    """Две строки и больше, и в них хотя бы два товара с ценой. ЧИСТАЯ."""
    from services import sales_catalog
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return len(lines) >= 2 and len(sales_catalog.from_text(text)) >= 2


def from_text(text: str) -> dict | None:
    """Материал из обычного сообщения или None, если предлагать нечего. ЧИСТАЯ."""
    text = (text or "").strip()
    name = channel_in(text)
    if name:
        return {"kind": "channel", "channel": name, "text": "", "entity": None, "seller": {}, "offer": False}
    if looks_like_price(text):
        return {"kind": "price", "channel": "", "text": text[:TEXT_CAP], "entity": None, "seller": {},
                "offer": False}
    return None


def from_forward(text: str, entity: dict | None, seller: dict, offer: bool) -> dict:
    """Материал из пересланного. entity — кто автор ({id, type, name, username}), None —
    автор скрыт. ЧИСТАЯ."""
    channel = ""
    if entity and entity.get("type") == "channel" and entity.get("username"):
        channel = str(entity["username"])
    return {"kind": "forward", "channel": channel, "text": (text or "").strip()[:TEXT_CAP],
            "entity": dict(entity) if entity else None, "seller": dict(seller or {}), "offer": bool(offer)}


def actions(m: dict) -> list[str]:
    """Подходящие действия, самое вероятное первым. ЧИСТАЯ."""
    kind = m.get("kind")
    if kind == "channel":
        return [CHECKUP, REGDATE, SHOP_CHANNEL, PAYCHECK]
    if kind == "price":
        return [SHOP_PRICE]
    out = []
    if m.get("offer"):
        out.append(PAYCHECK)
    if m.get("channel"):
        out.append(CHECKUP)
    if m.get("entity"):
        out.append(REGDATE)
    if m.get("channel"):
        out.append(SHOP_CHANNEL)
    if PAYCHECK not in out and (m.get("text") or m.get("seller")):
        out.append(PAYCHECK)
    return out


def prompt(m: dict) -> str:
    """Вопрос над кнопками. ЧИСТАЯ."""
    kind = m.get("kind")
    if kind == "channel":
        return f"Что сделать с каналом @{m['channel']}?"
    if kind == "price":
        return "Похоже на прайс. Что с ним сделать?"
    ent = m.get("entity") or {}
    who = f"@{ent['username']}" if ent.get("username") else str(ent.get("name") or "")
    return f"Что сделать с пересланным сообщением{' от ' + who if who else ''}?"
