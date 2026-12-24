"""Изображения: произвольные описания не передаются внешним моделям.

Без проверенного изолированного локального обработчика ИИ-иллюстрации
недоступны. Готовые одобренные изображения обрабатываются отдельно.
"""
from __future__ import annotations


def privacy_reason() -> str:
    return ("Защита конфиденциальности: генерация картинок локально недоступна; "
            "текст и описания не передаются внешним моделям")


async def decide_illustration(text: str, pillar: str = "") -> tuple[bool, str]:
    """Не отправлять текст поста или название рубрики для выбора иллюстрации."""
    return False, ""


_MAX_IMAGE_BYTES = 20 * 1024 * 1024


async def _download(img_url: str) -> bytes | None:
    """Адрес картинки пришёл в ответе провайдера — это внешние данные: только
    публичные адреса (картинка уходит в чат, внутренний ответ утёк бы туда же)
    и не больше лимита."""
    import aiohttp
    from services.security import public_http_session, read_capped
    if not str(img_url).startswith("https://"):
        return None
    try:
        async with public_http_session() as s:
            async with s.get(img_url, allow_redirects=False,
                             timeout=aiohttp.ClientTimeout(total=90)) as r:
                if r.status == 200:
                    return await read_capped(r, _MAX_IMAGE_BYTES)
    except Exception:
        pass
    return None


def image_generation_available() -> bool:
    """Наличие ключа или адреса провайдера не доказывает локальную обработку."""
    return False


async def generate_image_bytes(prompt: str) -> bytes | None:
    """Отказ до обнаружения провайдеров, создания клиента и передачи текста."""
    return None
