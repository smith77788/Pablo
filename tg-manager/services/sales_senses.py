"""Приватные вложения продавца: голос распознаётся локально, фото — нет.

Голосовое клиента — такая же реплика, как набранная: его распознаёт tinyasr
прямо в контейнере (services/local_stt), звук наружу не уходит, сторонних
провайдеров распознавания здесь нет и быть не должно
(tests/test_sales_senses_private_boundary.py). Пока локального распознавателя
нет (локальная среда, CI), файл не скачивается вовсе, а вызывающие сервисы
сохраняют прежний путь к человеку.

Локального зрения нет: фото не читается. Чистые правила сопоставления уже
известного описания с прайсом сохраняются отдельно.
"""
from __future__ import annotations

from typing import Optional

VOICE_KINDS = ("voice", "audio", "video_note")
VOICE_MAX_SEC = 180
TEXT_MAX = 1500
MATCH_MAX = 3
SPEECH_UNAVAILABLE = ("Локальное распознавание речи недоступно; "
                      "внешняя передача запрещена.")
SPEECH_FAILED = "Не разобрал запись."


def speech_ready() -> bool:
    """Есть ли локальный распознаватель. Дёшево, без запуска процесса."""
    from services import local_stt
    return local_stt.available()


async def transcribe(data: bytes, filename: str, owner_id: int, *, timeout: float = 40.0) -> Optional[str]:
    """Байты записи → текст, только локально. None — нет распознавателя или слов."""
    from services import local_stt
    if not data or not local_stt.available():
        return None
    text = await local_stt.recognize(data, max_seconds=VOICE_MAX_SEC)
    return text[:TEXT_MAX] if text else None


async def hear(http, token: str, owner_id: int, media: tuple, duration: int) -> Optional[str]:
    """Голосовое, аудио или кружок клиента → текст. Без локального распознавателя,
    дольше VOICE_MAX_SEC или не того вида — None, и файл даже не скачивается."""
    kind, file_id, size = media
    if kind not in VOICE_KINDS or not file_id or int(duration or 0) > VOICE_MAX_SEC:
        return None
    if not speech_ready():
        return None
    from services import sales_media
    got = await sales_media.download(http, token, file_id, int(size or 0))
    if not got:
        return None
    return await transcribe(got[0], got[1], int(owner_id))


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
