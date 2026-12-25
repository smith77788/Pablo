"""Обложки публикаций: локальная разметка без внешней генерации.

До появления проверяемой локальной модели внешняя генерация недоступна:
текст поста, производные от него описания и даже готовый prompt нельзя
передавать непрозрачным внешним сервисам. Существующие обложки сохраняются.
"""
from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import urlsplit


def cover_line(url: str) -> str:
    return f"![]({url})"


def has_cover(body: str) -> bool:
    return bool(re.search(r"^!\[[^\]\n]*\]\(https?://\S+\)\s*$", body or "", re.M))


def public_base() -> str:
    """Внешний адрес сервера мини-аппа — там отдаётся /media/u/{token}."""
    try:
        from config import MINI_APP_URL, PUBLIC_BASE_URL
    except Exception:  # noqa: BLE001
        return ""
    for raw in (PUBLIC_BASE_URL, MINI_APP_URL):
        parts = urlsplit((raw or "").strip())
        if parts.scheme == "https" and parts.netloc:
            return f"https://{parts.netloc}"
    return ""


async def scene_prompt(com: dict[str, Any], title: str, body: str) -> str:
    """Нет локальной модели: не читать пост и не передавать его провайдеру."""
    return ""


async def _post_json(url: str, body: dict, headers: dict[str, str]) -> Optional[dict]:
    return None


async def _gemini(provider, prompt: str) -> Optional[bytes]:
    return None


async def _openrouter(provider, prompt: str) -> Optional[bytes]:
    return None


async def _pollinations(prompt: str) -> Optional[bytes]:
    return None


async def generate_free_image(prompt: str) -> Optional[bytes]:
    """Внешние генераторы недоступны независимо от цены и настроек."""
    return None


async def make_cover(pool, com: dict[str, Any], title: str, body: str) -> str:
    """Нет доступной локальной обложки; не читать данные и не записывать медиа."""
    return ""


def strip_cover(body: str) -> str:
    """Убрать обложку из начала тела (первая непустая строка-картинка)."""
    lines = (body or "").split("\n")
    i = next((n for n, x in enumerate(lines) if x.strip()), None)
    if i is not None and re.fullmatch(r"!\[[^\]\n]*\]\(https?://\S+\)", lines[i].strip()):
        lines = lines[i + 1:]
    return "\n".join(lines).lstrip("\n")


def with_cover(body: str, url: str) -> str:
    """Поставить обложку первой строкой тела (после строки-дубля заголовка нет)."""
    return f"{cover_line(url)}\n\n{body}" if url and not has_cover(body) else body
