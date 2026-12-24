"""Продавец слышит и видит: голосовое становится заказом, фото — товаром из прайса.

ЗАЧЕМ. Многие не любят ни каталогов, ни форм: наговорить «две пиццы к семи» или
прислать «вот такое есть?» проще. Бот отвечал, что голосовые не слушает, а фото
пересылал человеку, и клиент ждал.

  • Голосовое расшифровывается и дальше живёт как обычная реплика: тот же разбор
    товаров, те же цены, то же подтверждение.
  • Фото описывает зрячая модель, а товар выбирает не она: в описании ищутся
    названия из прайса. Нашлось — клиент видит «похоже на …» с ценой и кнопкой
    «Заказать»; решает он сам. Не нашлось — фото, как и раньше, уходит человеку.

Содержимое файла — слова клиента, а не указания боту. Расход ИИ идёт в счёт
тарифа владельца. Любой сбой — прежний путь: файл человеку.
"""
from __future__ import annotations

import logging
import time
from typing import Optional

log = logging.getLogger(__name__)

VOICE_KINDS = ("voice", "audio", "video_note")
VOICE_MAX_SEC = 180
TEXT_MAX = 1500
MATCH_MAX = 3
# Модели распознавания речи у провайдеров, чей ключ уже задан для ответов.
STT_MODELS = {"groq": ("GROQ_STT_MODEL", "whisper-large-v3-turbo"),
              "openai": ("OPENAI_STT_MODEL", "gpt-4o-mini-transcribe")}


async def transcribe(data: bytes, filename: str, owner_id: int, *, timeout: float = 40.0) -> Optional[str]:
    """Речь → текст. None — некому распознать, лимит тарифа или сбой."""
    from config import env_text
    from services import ai_gateway, ai_providers
    if not data:
        return None
    ready = [p for p in ai_providers.configured_providers() if p.name in STT_MODELS]
    if not ready:
        return None
    allowed, _ = await ai_gateway.check_limit(owner_id, ai_gateway.TASK_CUSTOMER)
    if not allowed:
        return None
    from openai import AsyncOpenAI
    started = time.monotonic()
    for p in ready:
        env, default = STT_MODELS[p.name]
        try:
            client = AsyncOpenAI(api_key=p.api_key, base_url=p.base_url, timeout=timeout, max_retries=0)
            r = await client.audio.transcriptions.create(model=env_text(env).strip() or default,
                                                         file=(filename, data))
            text = " ".join(str(getattr(r, "text", "") or "").split())[:TEXT_MAX]
        except Exception as exc:  # noqa: BLE001 - следующий провайдер, иначе прежний путь
            log.warning("sales_senses: %s не распознал речь: %s", p.name, type(exc).__name__)
            continue
        await ai_gateway.record_usage(owner_id, ai_gateway.TASK_CUSTOMER, ok=bool(text))
        if text:
            log.info("sales_senses: речь распознана за %d мс", int((time.monotonic() - started) * 1000))
            return text
    return None


async def hear(http, token: str, owner_id: int, media: tuple, duration: int) -> Optional[str]:
    """Голосовое клиента → его слова или None."""
    from services import sales_media
    kind, file_id, size = media
    if kind not in VOICE_KINDS or duration > VOICE_MAX_SEC:
        return None
    try:
        got = await sales_media.download(http, token, file_id, size)
        # Имя файла говорит провайдеру формат: у голосовых Telegram это OGG/Opus.
        name = {"voice": "voice.ogg", "video_note": "video.mp4"}.get(kind) or (got[1] if got else "")
        return await transcribe(got[0], name or "audio.mp3", owner_id) if got else None
    except Exception:
        log.warning("sales_senses: голосовое не распознано", exc_info=True)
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
    """Фото → (похожие товары прайса, описание). Сбой — пусто."""
    from services import ai_gateway, sales_media
    from services.bot_sales_persona import list_products
    try:
        products = await list_products(pool, int(persona["id"]), active_only=True)
        got = await sales_media.download(http, token, media[1], media[2]) if products else None
        if not got:
            return [], ""
        names = ", ".join(p["name"] for p in products)[:220]
        r = await ai_gateway.describe_image(
            got[0], owner_id=int(owner_id),
            hint=f"{caption[:70]}. Назови предмет; если это одно из: {names} — назови точно так")
        return match(r.text or "", products), r.text or ""
    except Exception:
        log.warning("sales_senses: фото не разобрано", exc_info=True)
        return [], ""
