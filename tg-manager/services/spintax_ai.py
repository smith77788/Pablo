"""Вызов LLM для spintax-модуля — общий для бота и Mini App.

Произвольные system/user данные не передаются внешним провайдерам.
Вспомогательные функции каталога и классификации ошибок сохранены.
"""

from __future__ import annotations

import logging
import os

from services import llm_gate
from services.ai_providers import normalize_models
from services.spintax_service import SpintaxServiceError

log = logging.getLogger(__name__)

# Сильные модели специально для /spin. Порядок = приоритет; для OpenRouter
# переопределяется переменной окружения SPIN_MODELS (список через запятую).
_SPIN_PREFERRED_MODELS: dict[str, str] = {
    "openrouter": (
        "deepseek/deepseek-chat-v3-0324:free,"
        "meta-llama/llama-3.3-70b-instruct:free,"
        "google/gemini-2.0-flash-exp:free"
    ),
    "groq": "openai/gpt-oss-120b",
    "gemini": "gemini-2.0-flash",
}


class AiPaused(SpintaxServiceError):
    """Все подходящие модели на паузе по лимиту запросов — к ним не обращались.

    retry_at — когда освободится ближайшая. Вызывающий переносит работу на это
    время, а не считает её сбоем (см. services/llm_gate)."""

    def __init__(self, retry_at, detail: str = ""):
        self.retry_at = retry_at
        when = retry_at.strftime("%H:%M UTC") if retry_at else "позже"
        super().__init__(detail or f"ИИ на паузе по лимиту запросов до {when}")


def models_for(provider) -> list[str]:
    """Список моделей для /spin: сильные впереди, дефолтные провайдера — запас."""
    if provider.name == "openrouter":
        raw = os.getenv("SPIN_MODELS", "").strip() or _SPIN_PREFERRED_MODELS["openrouter"]
    else:
        raw = _SPIN_PREFERRED_MODELS.get(provider.name, "")
    preferred = [m.strip() for m in raw.split(",") if m.strip()]
    # запасные модели провайдера, которых ещё нет в списке
    return normalize_models(provider.name, preferred + provider.models)


class AiPrivacyBlocked(SpintaxServiceError):
    """Нет проверенного локального обработчика произвольного текста."""

    def __init__(self):
        super().__init__("Конфиденциальность: внешняя модель отключена для этого текста. "
                         "Проверенная локальная модель недоступна.")


def unavailable_reason() -> str:
    """Почему модель для произвольного текста не ответит; '' — ответит.

    Спрашивают ДО запуска операции: без этого комментинг ставился в очередь,
    подключал аккаунты к каналам и отказывал уже на каждом посте."""
    return "ИИ-тексты отключены: ваш текст не передаётся внешнему ИИ, а своей модели на сервере нет"


async def complete(system: str, user: str) -> str:
    """Закрытый по умолчанию путь: оба аргумента могут содержать приватные данные."""
    # Ни значение SPIN_MODELS, ни название задачи/провайдера не доказывают,
    # что запрос публичен или что сервер модели локальный и изолированный.
    raise AiPrivacyBlocked()


_GONE = "модель снята у провайдера"
_CUT = "ответ оборван по лимиту длины"


def explain_error(exc: Exception) -> str:
    """Ошибка провайдера → короткая причина по-русски (для журнала и экрана)."""
    status = getattr(exc, "status_code", None)
    text = (str(exc) + " " + str(getattr(exc, "body", "") or "")).lower()
    if status == 404 or "no endpoints found" in text or "model_not_found" in text \
            or "does not exist" in text or "decommission" in text \
            or "no longer available" in text or "unknown model" in text \
            or "invalid model" in text:
        return _GONE
    if status == 401 or "invalid api key" in text or "unauthorized" in text:
        return "ключ не принят"
    if status == 402 or "insufficient" in text or "credits" in text:
        return "на счёте нет средств"
    if status == 429 or "rate limit" in text:
        return "превышен лимит запросов"
    if "timeout" in text or "timed out" in text:
        return "не ответила вовремя"
    if isinstance(status, int) and status >= 500:
        return "сбой на стороне провайдера"
    if status == 403:
        return "доступ к модели запрещён"
    if status == 400:
        return "провайдер отклонил запрос"
    return "не удалось получить ответ от провайдера"


def summarize_failures(failures: list[tuple[str, str]]) -> str:
    """Все попытки → одно понятное сообщение: какие модели пробовали и почему нет."""
    if not failures:
        return "ИИ недоступен"
    by_reason: dict[str, list[str]] = {}
    for model, reason in failures:
        by_reason.setdefault(reason, []).append(model)
    parts = []
    for reason, models in by_reason.items():
        shown = ", ".join(models[:3]) + (f" и ещё {len(models) - 3}" if len(models) > 3 else "")
        parts.append(f"{reason}: {shown}")
    return (f"ИИ не ответил — перепробовано моделей: {len(failures)}. "
            + "; ".join(parts)
            + ". Если ошибка повторяется, сообщите администратору платформы: "
              "он проверит доступные модели и ключи ИИ.")[:900]


async def _live_free_models(client, limit: int = 4, *, excluded=(), scope: str = "") -> list[str]:
    """Живые бесплатные модели из каталога OpenRouter (сильные семейства первыми)."""
    try:
        page = await client.models.list()
        ids = [m.id for m in getattr(page, "data", []) or []]
    except Exception as exc:  # noqa: BLE001 - каталог недоступен — просто нечего добавить
        log.warning("ИИ: каталог моделей OpenRouter недоступен — %s", explain_error(exc))
        return []
    free = [i for i in ids if isinstance(i, str) and i.endswith(":free")]
    prefer = ("deepseek", "llama-3.3", "qwen", "gemini", "mistral-small", "gemma")

    def rank(mid: str) -> int:
        # «Думающие» модели тратят лимит ответа на рассуждения и обрывают текст — в конец.
        if any(k in mid for k in ("-r1", "think", "reason", "qwq")):
            return len(prefer) + 1
        for n, key in enumerate(prefer):
            if key in mid:
                return n
        return len(prefer)

    return await _eligible_models(sorted(free, key=rank), "openrouter", excluded, limit, scope)


async def _live_models(client, provider: str, limit: int = 4, *, excluded=(), scope: str = "") -> list[str]:
    """Замена из каталога: OpenRouter только бесплатные; Groq текстовые."""
    if provider == "openrouter":
        return await _live_free_models(client, limit, excluded=excluded, scope=scope)
    if provider != "groq":
        return []
    try:
        page = await client.models.list()
        ids = [m.id for m in getattr(page, "data", []) or []]
    except Exception as exc:  # noqa: BLE001 - каталог недоступен, продолжаем каскад
        log.warning("ИИ: каталог Groq недоступен — %s", explain_error(exc))
        return []
    # Groq также возвращает распознавание/синтез речи и защитные модели.
    chat = [m for m in ids if isinstance(m, str) and m
            and not any(part in m.lower() for part in
                        ("whisper", "tts", "guard", "orpheus", "compound"))]
    preferred = ("openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b")
    chat = list(dict.fromkeys(chat))
    chat.sort(key=lambda m: (preferred.index(m) if m in preferred else len(preferred), m))
    # Нельзя нормализовать каталог: преемник должен присутствовать в ответе API.
    return await _eligible_models(chat, provider, excluded, limit, scope)


async def _eligible_models(models: list[str], provider: str, excluded,
                           limit: int, scope: str = "") -> list[str]:
    """Лимит применяется после удаления повторов и уже отвергнутых моделей."""
    eligible: list[str] = []
    for model in dict.fromkeys(models):
        if model in excluded or await llm_gate.model_retired(provider, model, scope=scope):
            continue
        eligible.append(model)
        if len(eligible) >= limit:
            break
    return eligible
