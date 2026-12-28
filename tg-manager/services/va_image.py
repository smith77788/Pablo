"""VA public illustration catalog generation and legacy manually requested raster images.

VA refresh is independent of draft text; actual raster requests remain available
for the separate manual media workflow. VA publication uses validated local scenes.
"""
from __future__ import annotations

import base64
import logging

from config import env_text

log = logging.getLogger(__name__)

_IMG_SIZE = env_text("VA_IMAGE_SIZE", "1024x1024")


async def decide_illustration() -> str | None:
    """Generate the fixed public scene batch via the existing strict gateway lane."""
    from services import ai_gateway, va_catalog
    return await ai_gateway.complete(
        va_catalog.PUBLIC_BATCH, system=va_catalog.SYSTEM,
        task=ai_gateway.TASK_BACKGROUND, va_public_catalog=True,
        max_tokens=6000, temperature=0.5, timeout=20.0,
    )


async def _openai_image(provider, prompt: str) -> bytes | None:
    """OpenAI Images API ({base}/images/generations), ответ b64_json → bytes."""
    import aiohttp
    model = env_text("OPENAI_IMAGE_MODEL", "gpt-image-1")
    url = provider.base_url.rstrip("/") + "/images/generations"
    body = {"model": model, "prompt": prompt, "n": 1, "size": _IMG_SIZE,
            "response_format": "b64_json"}
    headers = {"Authorization": f"Bearer {provider.api_key}"}
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=body, headers=headers,
                              timeout=aiohttp.ClientTimeout(total=120)) as r:
                data = await r.json()
    except Exception:
        log.debug("va_image._openai_image: сбой запроса", exc_info=True)
        return None
    try:
        items = data.get("data") or []
        if not items:
            # gpt-image-1 на части аккаунтов недоступна → повторяем на dall-e-3.
            if model != "dall-e-3" and "model" in str(data.get("error", "")).lower():
                return await _openai_image_model(provider, prompt, "dall-e-3")
            return None
        b64 = items[0].get("b64_json")
        if b64:
            return base64.b64decode(b64)
        img_url = items[0].get("url")
        if img_url:
            return await _download(img_url)
    except Exception:
        log.debug("va_image._openai_image: разбор ответа", exc_info=True)
    return None


async def _openai_image_model(provider, prompt: str, model: str) -> bytes | None:
    import aiohttp
    url = provider.base_url.rstrip("/") + "/images/generations"
    body = {"model": model, "prompt": prompt, "n": 1, "size": _IMG_SIZE,
            "response_format": "b64_json"}
    headers = {"Authorization": f"Bearer {provider.api_key}"}
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=body, headers=headers,
                              timeout=aiohttp.ClientTimeout(total=120)) as r:
                data = await r.json()
        b64 = (data.get("data") or [{}])[0].get("b64_json")
        return base64.b64decode(b64) if b64 else None
    except Exception:
        return None


async def _gemini_image(provider, prompt: str) -> bytes | None:
    """Gemini/Imagen через generativelanguage predict. base_url у провайдера —
    OpenAI-совместимый (…/v1beta/openai/); для картинок берём нативный v1beta."""
    import aiohttp
    base = provider.base_url.split("/v1beta")[0].rstrip("/")
    model = env_text("GEMINI_IMAGE_MODEL", "imagen-3.0-generate-002")
    url = (f"{base}/v1beta/models/{model}:predict?key={provider.api_key}")
    body = {"instances": [{"prompt": prompt}],
            "parameters": {"sampleCount": 1}}
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=body,
                              timeout=aiohttp.ClientTimeout(total=120)) as r:
                data = await r.json()
        preds = data.get("predictions") or []
        if preds:
            b64 = preds[0].get("bytesBase64Encoded") or preds[0].get("image")
            if b64:
                return base64.b64decode(b64)
    except Exception:
        log.debug("va_image._gemini_image: сбой", exc_info=True)
    return None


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


def unavailable_reason() -> str:
    """Почему картинки не будет — словами владельца."""
    return "Генерация картинок не подключена: нужен ключ OpenAI или Gemini"


def image_generation_available() -> bool:
    """Есть ли провайдер, который умеет рисовать (тот же порядок, что ниже).

    Экран спрашивает это ДО публикации: без провайдера `generate_image_bytes`
    молча отдаёт None, и пост уходит текстом, хотя владелец просил картинку.
    """
    try:
        from services import ai_providers
        names = {p.name for p in ai_providers.configured_providers()}
    except Exception:
        return False
    return bool(names & {"openai", "gemini"})


async def generate_image_bytes(prompt: str) -> bytes | None:
    """Сгенерировать картинку по промпту первым доступным провайдером.

    Порядок: OpenAI Images → Gemini/Imagen. Fail-open → None (пост без картинки).
    """
    prompt = (prompt or "").strip()
    if not prompt:
        return None
    try:
        from services import ai_providers
        provs = {p.name: p for p in ai_providers.configured_providers()}
    except Exception:
        return None
    p = provs.get("openai")
    if p:
        b = await _openai_image(p, prompt)
        if b:
            return b
    p = provs.get("gemini")
    if p:
        b = await _gemini_image(p, prompt)
        if b:
            return b
    return None
