"""Приватные вложения продавца: распознавание только при проверенном локальном пути.

Локальные распознаватели речи и изображений не подтверждены. Содержимое
не скачивается ради модели, а вызывающие сервисы сохраняют прежний путь к
человеку. Чистые правила сопоставления уже известного описания с прайсом
сохраняются отдельно.
"""
from __future__ import annotations

from typing import Optional

VOICE_KINDS = ("voice", "audio", "video_note")
VOICE_MAX_SEC = 180
TEXT_MAX = 1500
MATCH_MAX = 3
SPEECH_UNAVAILABLE = ("Локальное распознавание речи недоступно; "
                      "внешняя передача запрещена.")


async def transcribe(data: bytes, filename: str, owner_id: int, *, timeout: float = 40.0) -> Optional[str]:
    """Нет подтверждённого локального STT; не читать данные и не искать провайдера."""
    return None


async def hear(http, token: str, owner_id: int, media: tuple, duration: int) -> Optional[str]:
    """Не скачивать приватный файл для неподтверждённого распознавания."""
    return None


def match(description: str, products: list[dict]) -> list[dict]:
    """Товары прайса, названные в описании фото. ЧИСТАЯ.

    Больше MATCH_MAX совпадений — это уже не узнавание, а угадывание: пусто."""
    from services import sales_cart, sales_guard
    hits = [p for p in sales_guard._mentioned(products, description or "") if sales_cart.available(p)]
    return hits if 0 < len(hits) <= MATCH_MAX else []


def reply_text(hits: list[dict], persona: dict) -> str:
    """«Похоже на …» с ценами. ЧИСТАЯ."""
    from services.bot_sales_persona import catalog_currency, format_price
    show = persona.get("disclose_prices", True)
    rows = [f"• {p['name']}" + (f" — {format_price(int(p['price_cents']), catalog_currency(persona))}"
                                if show and int(p.get("price_cents") or 0) > 0 else "") for p in hits]
    return "По фото похоже на то, что у нас есть:\n" + "\n".join(rows) + "\n\nЭто то, что нужно?"


def markup(hits: list[dict]) -> dict:
    from services.sales_showcase import CALLBACK_PREFIX
    return {"inline_keyboard": [[{"text": f"🛒 {p['name']}"[:60], "callback_data": f"{CALLBACK_PREFIX}buy:{p['id']}"}]
                                for p in hits]}


async def look(pool, http, token: str, owner_id: int, persona: dict, media: tuple,
               caption: str) -> tuple[list[dict], str]:
    """Нет подтверждённого локального зрения; не читать прайс или фото."""
    return [], ""
