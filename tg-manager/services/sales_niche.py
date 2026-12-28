"""Сценарий под нишу при запуске менеджера продаж.

В мастере запуска владелец выбирает тип бизнеса: кофейня, магазин одежды,
услуги по записи, доставка еды. Сценарий задаёт то, как менеджер ведёт
разговор в этой нише: что спрашивает при заказе, какие поля нужны, когда зовёт
человека, тон. Фактов о бизнесе (цены, часы, сроки) сценарий не придумывает:
их владелец даёт сам на следующих шагах, а здесь только примеры-подсказки для
полей прайса и доставки.

Применяется только к пустым полям: то, что владелец уже написал, не трогаем.
"""
from __future__ import annotations

NICHES: dict[str, dict] = {
    "coffee": {
        "title": "☕ Кофейня или кафе",
        "fields": {
            "tone": "тёплый и дружелюбный, коротко",
            "order_rules": ("Уточни, с собой или в зале, размер напитка и молоко. "
                            "Спроси, к какому времени приготовить."),
            "handoff_triggers": "банкет, мероприятие, предзаказ на компанию",
        },
        "order_fields": ["Имя", "Телефон", "К какому времени приготовить"],
        "price_example": "Капучино 0,3 — 70\nЛатте 0,4 — 85\nЧизкейк — 95",
        "delivery_example": "Самовывоз — 0\nКурьер по району — 50 — 30-45 минут",
    },
    "clothes": {
        "title": "👗 Магазин одежды",
        "fields": {
            "tone": "внимательный, как консультант в зале",
            "order_rules": ("Перед заказом уточни размер и цвет. Если клиент сомневается "
                            "в размере, спроси рост и обычный размер. Про обмен и возврат "
                            "отвечай только по правилам из базы знаний."),
            "handoff_triggers": "обмен, брак, оптом",
        },
        "order_fields": ["Имя", "Телефон", "Адрес доставки"],
        "price_example": "Футболка базовая (S–XL) — 450\nХуди оверсайз — 1200\nДжинсы прямые — 1500",
        "delivery_example": "Новая Почта — 70 — 1-2 дня\nКурьер по городу — 100 — в день заказа",
    },
    "services": {
        "title": "💇 Услуги по записи",
        "fields": {
            "tone": "вежливый и спокойный",
            "order_rules": ("Запиши клиента: узнай услугу, удобные дату и время. Не говори, "
                            "что время свободно или занято, пока его не подтвердит человек: "
                            "передай запрос и скажи, что подтвердят."),
            "handoff_triggers": "перенести запись, отменить запись, жалоба",
        },
        "order_fields": ["Имя", "Телефон", "Желаемые дата и время"],
        "price_example": "Стрижка мужская — 300\nОкрашивание — от 900\nМаникюр — 400",
        "delivery_example": "",
    },
    "food": {
        "title": "🍕 Доставка еды",
        "fields": {
            "tone": "быстрый и дружелюбный",
            "order_rules": ("Уточни состав, количество, адрес и к какому времени доставить. "
                            "Если клиент выбирает блюда с орехами, молоком или глютеном, "
                            "спроси про аллергию."),
            "handoff_triggers": "опоздал, холодное, не привезли",
        },
        "order_fields": ["Имя", "Телефон", "Адрес доставки"],
        "price_example": "Пицца Маргарита 30 см — 180\nРолл Филадельфия — 220\nКола 0,5 — 35",
        "delivery_example": "Курьер — 0 — 40-60 минут\nСамовывоз — 0",
    },
}


def options() -> list[dict]:
    """[{key, title}] для мастера. ЧИСТАЯ."""
    return [{"key": k, "title": v["title"]} for k, v in NICHES.items()]


def plan(niche: str, persona: dict) -> dict:
    """Что записать в менеджера: только пустые поля. ЧИСТАЯ."""
    n = NICHES.get(str(niche or ""))
    if not n:
        return {}
    out = {k: v for k, v in n["fields"].items() if not str(persona.get(k) or "").strip()}
    if not persona.get("order_fields"):
        out["order_fields"] = list(n["order_fields"])
    return out


async def apply(pool, persona: dict, owner_id: int, niche: str) -> dict:
    """Применить сценарий. {applied: [поля], price_example, delivery_example}."""
    n = NICHES.get(str(niche or ""))
    if not n:
        raise ValueError("Такого типа бизнеса нет")
    fields = plan(niche, persona)
    if fields:
        from services import bot_sales_persona as bsp
        await bsp.update_persona(pool, int(persona["id"]), int(owner_id), **fields)
    return {"applied": sorted(fields), "price_example": n["price_example"],
            "delivery_example": n["delivery_example"]}
