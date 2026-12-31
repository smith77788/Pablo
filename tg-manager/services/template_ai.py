"""ИИ-черновик шаблона сообщения — одна дверь для бота и мини-аппа.

В боте («Шаблоны → ✨ AI-генерация») владелец описывал шаблон словами, а ИИ
писал готовый текст. В мини-аппе шаблоны те же (одна таблица
asset_templates, database/repos/templates.py), но написать их с ИИ было
нельзя (паритет 28.12.2026). Запрос идёт через ai_gateway: лимиты llm_gate,
учёт и дневной потолок на владельца — как у бота.
"""
from __future__ import annotations

SYSTEM = (
    "Ты помощник по написанию сообщений для Telegram-ботов. "
    "Пиши ТОЛЬКО текст шаблона — без заголовков, пояснений, кавычек вокруг ответа. "
    "Используй HTML-теги для форматирования: <b>жирный</b>, <i>курсив</i>. "
    "Плейсхолдеры пиши в формате {{NAME}}. "
    "Длина — до 1000 символов. Тон — согласно запросу пользователя."
)
PROMPT_MAX = 1000
MIN_PLAN = "starter"


def prompt_for(description: str) -> str:
    return f"Создай шаблон сообщения для Telegram-бота: {description}"


async def generate(description: str, owner_id: int | None) -> str | None:
    """Текст шаблона по описанию; None — ИИ не ответил."""
    from services import ai_gateway

    text = await ai_gateway.complete(prompt_for(description), system=SYSTEM,
                                     task=ai_gateway.TASK_ASSISTANT,
                                     owner_id=owner_id, max_tokens=800)
    text = (text or "").strip()
    return text[:4096] or None
