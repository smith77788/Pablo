"""Вызов LLM для spintax-модуля — общий для бота и Mini App.

Перебирает уже подключённые провайдеры (OpenRouter/Groq/Gemini/Ollama) через
OpenAI-совместимый API и возвращает сырой ответ модели. Для качества специально
использует сильные модели (слабые 3B/7B дают брак: чужой язык, выдуманные слова,
потерю смысла) — их можно переопределить переменной окружения ``SPIN_MODELS``.
"""

from __future__ import annotations

import logging
import os

from services import llm_gate
from services.ai_providers import (
    OPENROUTER_DEFAULT_BASE_URL,
    configured_providers,
    extra_params,
    normalize_models,
    rank_free_models,
)
from services.logger import log_exc_swallow
from services.spintax_service import SpintaxServiceError

log = logging.getLogger(__name__)

_SPIN_TEMPERATURE = 0.35  # низкая: модель точнее следует тексту, меньше «творчества»
_AUTO_FREE_UNAVAILABLE = (
    "Автоматический запрос не отправлен: нет модели :free на официальном маршруте OpenRouter. "
    "Стоимость других маршрутов не подтверждена."
)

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


def unavailable_reason() -> str:
    """Почему ИИ-текст заведомо не получится; '' — есть кому ответить.

    Спрашивают ДО запуска операции: без этого комментинг подключал аккаунты к
    каналам и отказывал уже на каждом посте."""
    from services import ai_claude
    if ai_claude.enabled() or configured_providers():
        return ""
    return "ИИ не подключён: нет ключа ни одной модели, писать комментарии нечем"


async def complete(system: str, user: str, *, paid_fallback: bool = True) -> str:
    """Единичный запрос к LLM. Ручной путь перебирает настроенные
    OpenAI-совместимые провайдеры; Claude только в запас.

    До 27.12.2026 Claude шёл первым и с самой дорогой моделью: посты каналов и
    комментарии, которые пишутся сами, без человека, опустошили счёт.
    Владелец: «Я же говорил использовать бесплатные модели». paid_fallback=False
    — для автоматики: только официальный OpenRouter и модели, отмеченные :free
    в существующем классификаторе. Это допуск, не проверка фактического тарифа.
    Подтверждённый лимит остаётся AiPaused."""
    providers = configured_providers()
    if not paid_fallback:
        return await _free_complete(system, user, providers, strict_free=True)

    from services import ai_claude
    free_error: SpintaxServiceError | None = None
    if providers:
        try:
            return await _free_complete(system, user, providers)
        except SpintaxServiceError as exc:
            free_error = exc

    # Модели на паузе по лимиту (services/llm_gate) пропускаются без запроса:
    # повторный удар в исчерпанный лимит только сжигает остаток квоты.
    paused: list = []
    if paid_fallback and ai_claude.enabled():
        until = await llm_gate.blocked_until("anthropic", ai_claude.MODEL)
        if until:
            paused.append(until)
        else:
            try:
                text = await ai_claude.complete(system, user)
                if text.strip():
                    await llm_gate.note_ok("anthropic", ai_claude.MODEL)
                    return text
                await llm_gate.note_call("anthropic", ok=False)
            except Exception as exc:  # noqa: BLE001 - запасного пути дальше нет
                lim = await llm_gate.note_limit("anthropic", ai_claude.MODEL, exc)
                if lim:
                    paused.append(lim)
                else:
                    await llm_gate.note_call("anthropic", ok=False)
                log_exc_swallow(log, "spin: Claude в запасе тоже не ответил")
    if free_error is not None:
        raise free_error
    if paused:
        raise AiPaused(min(paused))
    if ai_claude.enabled():
        raise SpintaxServiceError("Claude не ответил, других AI-провайдеров нет")
    raise SpintaxServiceError(
        "AI не настроен: добавьте ANTHROPIC_API_KEY, OPENROUTER_API_KEY, "
        "GROQ_API_KEY или GEMINI_API_KEY"
    )


def _automatic_free_models(models: list[str]) -> list[str]:
    """Тот же классификатор :free, без перестановки приоритетов моделей."""
    free = set(rank_free_models(models))
    return [model for model in models if model in free]


async def _free_complete(system: str, user: str, providers: list, *,
                         strict_free: bool = False) -> str:
    """Перебор OpenAI-совместимых провайдеров; кидает SpintaxServiceError/AiPaused."""
    # Не считаем имя провайдера или OpenAI-совместимость доказательством тарифа.
    # В автоматике проверяем маршрут и эффективные модели (включая SPIN_MODELS)
    # до создания SDK и даже до запроса каталога.
    attempts = []
    for provider in providers:
        if not strict_free:
            attempts.append((provider, None))
            continue
        if provider.name != "openrouter" or provider.base_url not in (
            OPENROUTER_DEFAULT_BASE_URL, OPENROUTER_DEFAULT_BASE_URL + "/"
        ):
            continue
        admitted = _automatic_free_models(models_for(provider))
        if admitted:
            attempts.append((provider, admitted))
    if strict_free and not attempts:
        raise SpintaxServiceError(_AUTO_FREE_UNAVAILABLE)

    paused: list = []
    try:
        from openai import AsyncOpenAI
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise SpintaxServiceError("библиотека openai не установлена") from exc

    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    failures: list[tuple[str, str]] = []
    for provider, admitted in attempts:
        client = AsyncOpenAI(api_key=provider.api_key, base_url=provider.base_url, timeout=45.0)
        scope = llm_gate.retirement_scope(provider)
        tried: list[str] = []
        models = list(models_for(provider) if admitted is None else admitted)
        discovered = False
        had_retired = False
        while models or (had_retired and not discovered):
            if not models:
                discovered = True
                models = await _live_models(client, provider.name, excluded=tried, scope=scope)
                if strict_free:
                    models = _automatic_free_models(models)
                if not models:
                    break
            model = models.pop(0)
            if model in tried:
                continue
            tried.append(model)
            if await llm_gate.model_retired(provider.name, model, scope=scope):
                had_retired = True
                failures.append((f"{provider.name}/{model}", _GONE))
                continue
            until = await llm_gate.blocked_until(provider.name, model)
            if until:
                paused.append(until)
                continue
            try:
                extra = extra_params(provider.name, model)
                response = await client.chat.completions.create(
                    model=model,
                    messages=messages,
                    max_tokens=4000,
                    temperature=_SPIN_TEMPERATURE,
                    **({"extra_body": extra} if extra else {}),
                )
                choice = response.choices[0]
                text = choice.message.content or ""
                if getattr(choice, "finish_reason", None) == "length":
                    # Модель упёрлась в лимит ответа (у «думающих» моделей его съедают
                    # рассуждения): текст оборван на полуслове — в канал такой не отдаём.
                    failures.append((f"{provider.name}/{model}", _CUT))
                    log.warning("ИИ: %s/%s — %s", provider.name, model, _CUT)
                elif text.strip():
                    await llm_gate.note_ok(provider.name, model)
                    return text
                else:
                    failures.append((f"{provider.name}/{model}", "пустой ответ"))
                await llm_gate.note_call(provider.name, ok=False)
            except Exception as exc:  # noqa: BLE001 - failover по провайдерам
                lim = await llm_gate.note_limit(provider.name, model, exc)
                if lim:
                    paused.append(lim)
                else:
                    await llm_gate.note_call(provider.name, ok=False)
                reason = explain_error(exc)
                if reason == _GONE:
                    had_retired = True
                    await llm_gate.note_retired(provider.name, model, scope=scope)
                failures.append((f"{provider.name}/{model}", reason))
                log.warning("ИИ: %s/%s не ответил — %s", provider.name, model, reason)
    # Снятые варианты не участвуют в решении о квоте действующих моделей.
    # Это важно и на первом отказе, и при пропуске уже запомненной модели.
    live_failures = [(m, r) for m, r in failures if r != _GONE]
    if paused and all(r in ("превышен лимит запросов", "на счёте нет средств")
                      for _, r in live_failures):
        # Ни одна модель не отказала по иной причине: всё упёрлось в лимиты —
        # это пауза до сброса, а не поломка.
        raise AiPaused(min(paused))
    raise SpintaxServiceError(summarize_failures(failures))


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
