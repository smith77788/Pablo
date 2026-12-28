"""Claude (Anthropic) — первоклассный путь генерации через официальный SDK.

Длинные тексты по умолчанию пишет та же модель, что и живой разговор
(CHAT_MODEL ниже), с adaptive thinking и effort=medium. Вызов
идёт СТРИМИНГОМ (`messages.stream` + `get_final_message`): при большом
`max_tokens` не-стриминговый запрос упирается в HTTP-таймаут SDK, поэтому
стриминг обязателен, а не опция.

Подключение — БЕЗ обязательного API-ключа: SDK сам резолвит креды окружения по
цепочке (см. ниже). Поддерживаются три способа, в порядке приоритета:
  1) явный API-ключ  — `ANTHROPIC_API_KEY` (env или override из БД);
  2) явный auth-token — `ANTHROPIC_AUTH_TOKEN` (env или override из БД) —
     подключение напрямую по Bearer-токену, без API-ключа;
  3) ambient (OAuth-профиль на диске / Workload Identity Federation / любой
     дефолтный резолв SDK) — включается флагом `ANTHROPIC_USE_AMBIENT=1`, чтобы
     не пытаться подключиться, когда ничего не настроено.
Если ничего не задано — `enabled()` = False, и вызывающий уходит на
OpenAI-совместимый failover. SDK импортируется лениво: отсутствие пакета
`anthropic` не ломает импорт модуля. Базовый URL — `ANTHROPIC_BASE_URL`
(если задан в окружении), иначе дефолт SDK.

Переопределения через env: ANTHROPIC_MODEL, ANTHROPIC_EFFORT, ANTHROPIC_MAX_TOKENS.
"""

from __future__ import annotations

import logging
import os

from services.ai_providers import _key

log = logging.getLogger(__name__)

# Модель длинных текстов (посты, шаблоны, рерайт). По умолчанию — та же,
# что у живого разговора: две разные модели по умолчанию означали, что
# старая оставалась в работе после смены поколения (так и было: тексты шли
# через модель прошлого поколения, дороже и медленнее текущей).
# Модель по умолчанию — самая дешёвая из текущего поколения Claude. 23.12.2026
# счёт Anthropic опустел: посты, реплики, решения о картинках и автономный
# разработчик шли через самую дорогую модель с рассуждениями effort=high и
# потолком ответа 64000 токенов. Дешёвая модель стоит в десятки раз меньше
# (0,10 / 0,50 $ за миллион токенов против 4 / 20 $), а для постов и реплик её
# хватает. Владелец 27.12 попросил, чтобы кредитов хватало на всё. Вернуть
# дорогую модель — ANTHROPIC_MODEL / ANTHROPIC_CHAT_MODEL в деплое.
# Потолок ответа 8000: пост в Telegram — не больше 4096 символов, а запас
# покрывает рассуждения; длинный ответ просит у complete_with_usage сам
# вызывающий (автономный разработчик).
_DEFAULT_MODEL = "claude-haiku-5-5"
MODEL: str = os.getenv("ANTHROPIC_MODEL", _DEFAULT_MODEL)
_env = os.getenv  # quality-gate: allow-env — модель и потолки Claude задаются в деплое
EFFORT: str = _env("ANTHROPIC_EFFORT", "medium")
_DEFAULT_MAX_TOKENS = 8000


def _max_tokens() -> int:
    try:
        return int(_env("ANTHROPIC_MAX_TOKENS", str(_DEFAULT_MAX_TOKENS)))
    except (TypeError, ValueError):
        return _DEFAULT_MAX_TOKENS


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


async def chat(system: str, messages: list[dict], *, max_tokens: int = 400,
               timeout: float = 30.0, max_retries: int | None = None) -> tuple[str, dict]:
    """Многоходовый диалог (system + история user/assistant) — для разговоров с
    клиентом. Возвращает (текст, usage), где usage = {input_tokens,
    output_tokens, model}. Отказ модели (stop_reason=refusal) и пустой ответ —
    исключение: вызывающий уходит на другого провайдера, клиент без ответа не
    остаётся."""
    if not enabled():
        raise RuntimeError("Anthropic не настроен")
    client = _make_client(timeout, max_retries)
    # Claude принимает только user/assistant в messages; первая реплика — user.
    clean = [{"role": m["role"], "content": str(m.get("content") or "")}
             for m in messages if m.get("role") in ("user", "assistant")
             and str(m.get("content") or "").strip()]
    while clean and clean[0]["role"] != "user":
        clean.pop(0)
    if not clean:
        raise ValueError("пустой диалог")
    message = await client.messages.create(
        model=CHAT_MODEL,
        max_tokens=max(int(max_tokens or 0), _CHAT_MIN_TOKENS),
        output_config={"effort": CHAT_EFFORT},
        system=system,
        messages=clean,
    )
    if getattr(message, "stop_reason", None) == "refusal":
        raise RuntimeError("модель отказалась отвечать")
    text = _extract_text(message)
    if not text:
        raise RuntimeError("пустой ответ")
    usage = getattr(message, "usage", None)
    return text, {
        "model": CHAT_MODEL,
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
    }


async def describe_image(system: str, b64: str, media_type: str, ask: str, *,
                         timeout: float = 30.0) -> tuple[str, dict]:
    """Описание картинки моделью чата (Claude видит изображения). Кидает при
    отказе — вызывающий уходит на запасного провайдера."""
    if not enabled():
        raise RuntimeError("Anthropic не настроен")
    client = _make_client(timeout)
    message = await client.messages.create(
        model=CHAT_MODEL,
        max_tokens=_CHAT_MIN_TOKENS,
        output_config={"effort": CHAT_EFFORT},
        system=system,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                         "data": b64}},
            {"type": "text", "text": ask}]}],
    )
    if getattr(message, "stop_reason", None) == "refusal":
        raise RuntimeError("модель отказалась описывать")
    text = _extract_text(message)
    if not text:
        raise RuntimeError("пустой ответ")
    usage = getattr(message, "usage", None)
    return text, {"model": CHAT_MODEL,
                  "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
                  "output_tokens": int(getattr(usage, "output_tokens", 0) or 0)}


async def complete(system: str, user: str, *, timeout: float = 120.0) -> str:
    """Единичный запрос к Claude (модель MODEL, adaptive thinking, effort
    EFFORT), стримингом. Возвращает текст ответа. Кидает, если ключ не задан или SDK/сеть
    отказали (вызывающий делает failover)."""
    if not enabled():
        raise RuntimeError("Anthropic не настроен: задайте ANTHROPIC_API_KEY, "
                           "ANTHROPIC_AUTH_TOKEN или ANTHROPIC_USE_AMBIENT=1")
    client = _make_client(timeout)
    # Стриминг обязателен при большом max_tokens (иначе таймаут SDK); финальное
    # сообщение берём через get_final_message() — не нужно ловить события руками.
    async with client.messages.stream(
        model=MODEL,
        max_tokens=_max_tokens(),
        thinking={"type": "adaptive"},
        output_config={"effort": EFFORT},
        system=system,
        messages=[{"role": "user", "content": user}],
    ) as stream:
        message = await stream.get_final_message()
    return _extract_text(message)


async def complete_with_usage(system: str, user: str, *, max_tokens: int = 32000,
                              timeout: float = 600.0) -> tuple[str, dict]:
    """Как complete, но со своим потолком ответа и с расходом токенов:
    (текст, {model, input_tokens, output_tokens}). Нужен тем, кто держит свой
    бюджет на модель (автономный разработчик, services/autodev.py)."""
    if not enabled():
        raise RuntimeError("Anthropic не настроен")
    client = _make_client(timeout, max_retries=1)
    async with client.messages.stream(
        model=MODEL,
        max_tokens=max(2000, int(max_tokens or 0)),
        thinking={"type": "adaptive"},
        output_config={"effort": EFFORT},
        system=system,
        messages=[{"role": "user", "content": user}],
    ) as stream:
        message = await stream.get_final_message()
    if getattr(message, "stop_reason", None) == "refusal":
        raise RuntimeError("модель отказалась отвечать")
    usage = getattr(message, "usage", None)
    return _extract_text(message), {
        "model": MODEL,
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
    }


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
