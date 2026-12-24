"""Anthropic connectivity diagnostics only.

The arbitrary text/image entry points reject every input before configuration
or SDK access. A fixed diagnostic ping tests connectivity, not permission to
process user data.
"""

from __future__ import annotations

import logging
import os

from services.ai_providers import _key
from services.ai_gateway import PRIVACY_MESSAGE

log = logging.getLogger(__name__)

# Модель длинных текстов (посты, шаблоны, рерайт). По умолчанию — та же,
# что у живого разговора: две разные модели по умолчанию означали, что
# старая оставалась в работе после смены поколения (так и было: тексты шли
# через модель прошлого поколения, дороже и медленнее текущей).
# effort=high, а не xhigh: на xhigh ответ с потолком в 64000 токенов не
# укладывался в таймаут вызова (120 с), и текст уходил к запасному
# провайдеру. Рассуждения включаем явно — так запрос одинаков на всех моделях.
_DEFAULT_MODEL = "claude-opus-5-5"
MODEL: str = os.getenv("ANTHROPIC_MODEL", _DEFAULT_MODEL)
EFFORT: str = os.getenv("ANTHROPIC_EFFORT", "high")


def _max_tokens() -> int:
    try:
        return int(os.getenv("ANTHROPIC_MAX_TOKENS", "64000"))
    except (TypeError, ValueError):
        return 64000


def _explicit_credential() -> tuple[str | None, str | None]:
    """Явный кред: ('api_key', k) | ('auth_token', t) | (None, None)."""
    api_key = _key("ANTHROPIC_API_KEY")
    if api_key:
        return "api_key", api_key
    auth_token = _key("ANTHROPIC_AUTH_TOKEN")
    if auth_token:
        return "auth_token", auth_token
    return None, None


def _ambient_allowed() -> bool:
    """Разрешён ли keyless-резолв кредов SDK (OAuth-профиль/WIF/дефолт SDK) —
    «модели без ключа». Флаг ANTHROPIC_USE_AMBIENT читается через _key: сначала
    override из БД (тумблер в админке), затем переменная окружения. Так режим
    включается и из UI (override), и из env."""
    val = (_key("ANTHROPIC_USE_AMBIENT") or os.getenv("ANTHROPIC_USE_AMBIENT", "") or "")
    return val.strip().lower() in ("1", "true", "yes", "on")


def enabled() -> bool:
    """True, если есть чем подключиться: явный ключ/токен или ambient-режим."""
    kind, _val = _explicit_credential()
    return bool(kind) or _ambient_allowed()


def _make_client(timeout: float, max_retries: int | None = None):
    """Собрать AsyncAnthropic: явный ключ/токен, иначе — keyless (SDK резолвит
    креды окружения: OAuth-профиль, WIF, ANTHROPIC_BASE_URL).

    `max_retries` — повторы SDK (по умолчанию у SDK их два, и каждый ждёт
    полный `timeout`); None — оставить как у SDK."""
    from anthropic import AsyncAnthropic  # ленивый импорт

    extra = {} if max_retries is None else {"max_retries": int(max_retries)}
    kind, val = _explicit_credential()
    if kind == "api_key":
        return AsyncAnthropic(api_key=val, timeout=timeout, **extra)
    if kind == "auth_token":
        return AsyncAnthropic(auth_token=val, timeout=timeout, **extra)
    # keyless: без явного креда — SDK резолвит окружение сам (auth_token из env,
    # OAuth-профиль на диске, Workload Identity Federation).
    return AsyncAnthropic(timeout=timeout, **extra)


def _extract_text(message) -> str:
    """Собрать текст из блоков ответа, пропустив thinking-блоки (при adaptive
    thinking в content приходят и они, у Opus 4.8 их текст по умолчанию пуст)."""
    parts = []
    for block in getattr(message, "content", None) or []:
        if getattr(block, "type", None) == "text":
            parts.append(getattr(block, "text", "") or "")
    return "".join(parts).strip()


# Живой разговор с клиентом (продавец в боте, AI-автоответ): важна скорость и
# надёжность, а не глубина рассуждений. Отдельная модель и низкий effort —
# чтобы ответ клиенту не ждал минуту, как пост в канал на xhigh.
CHAT_MODEL: str = os.getenv("ANTHROPIC_CHAT_MODEL", _DEFAULT_MODEL)
CHAT_EFFORT: str = os.getenv("ANTHROPIC_CHAT_EFFORT", "low")
# Запас под рассуждения: при adaptive thinking они входят в max_tokens, и
# потолок «400 токенов на реплику» оборвал бы ответ раньше, чем модель его начнёт.
_CHAT_MIN_TOKENS = 2000


class PrivateInferenceUnavailable(RuntimeError):
    """No verified isolated local inference route for opaque input."""


async def chat(system: str, messages: list[dict], *, max_tokens: int = 400,
               timeout: float = 30.0, max_retries: int | None = None) -> tuple[str, dict]:
    raise PrivateInferenceUnavailable(PRIVACY_MESSAGE)


async def describe_image(system: str, b64: str, media_type: str, ask: str, *,
                         timeout: float = 30.0) -> tuple[str, dict]:
    raise PrivateInferenceUnavailable(PRIVACY_MESSAGE)


async def complete(system: str, user: str, *, timeout: float = 120.0) -> str:
    raise PrivateInferenceUnavailable(PRIVACY_MESSAGE)


async def complete_with_usage(system: str, user: str, *, max_tokens: int = 32000,
                              timeout: float = 600.0) -> tuple[str, dict]:
    raise PrivateInferenceUnavailable(PRIVACY_MESSAGE)


# ── Живая проверка: принят ли ключ и доступна ли модель ─────────────────────
def ping_reason(exc: BaseException) -> str:
    """Причина сбоя проверки — по-русски, для владельца. По коду ответа, а не
    по классу исключения: так одинаково читаются ответы и прямого API, и
    прокси (ANTHROPIC_BASE_URL)."""
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status_reason(status)


def status_reason(status: int | None) -> str:
    """Русская причина по HTTP-коду ответа провайдера ИИ (общая для Claude и
    OpenAI-совместимых)."""
    if status is None:
        return "нет связи с сервисом"
    if status == 401:
        return "ключ не принят"
    if status == 403:
        return "у ключа нет доступа к модели"
    if status == 404:
        return "модель не найдена"
    if status == 429:
        return "исчерпан лимит запросов или баланс"
    if status in (400, 402):
        return "запрос отклонён: проверьте баланс аккаунта"
    if status >= 500:
        return "сервис временно недоступен"
    return f"ошибка сервиса ({status})"


async def _ping_model(client, model: str) -> None:
    # Настоящий запрос по тому же пути, что и работа: подтверждает и ключ, и
    # доступ к модели. Минимум токенов, низкий effort — проверка стоит копейки.
    await client.messages.create(
        model=model,
        max_tokens=64,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": "Ответь одним словом: да"}],
    )


async def ping(timeout: float = 15.0) -> dict:
    """Проверить Claude живым запросом. Возвращает
    {name, ok, ms, models, reason}; не бросает. Проверяются обе модели —
    разговора и длинных текстов, — если они разные."""
    import asyncio
    import time as _time

    models = list(dict.fromkeys([CHAT_MODEL, MODEL]))
    out = {"name": "Claude", "models": models}
    if not enabled():
        return {**out, "ok": False, "ms": 0, "reason": "ключ не задан"}
    t0 = _time.monotonic()
    try:
        client = _make_client(timeout, max_retries=0)
        await asyncio.gather(*[_ping_model(client, m) for m in models])
    except Exception as exc:
        return {**out, "ok": False, "ms": int((_time.monotonic() - t0) * 1000),
                "reason": ping_reason(exc)}
    return {**out, "ok": True, "ms": int((_time.monotonic() - t0) * 1000),
            "reason": ""}
