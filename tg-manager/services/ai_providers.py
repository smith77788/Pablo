"""Provider selection for Infragram AI.

OpenRouter, Groq and Gemini expose OpenAI-compatible chat completions APIs, so
the assistant can keep one tool-calling path while rotating providers.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

# Переопределения ключей из БД (platform_settings) имеют приоритет над env.
# Позволяет настраивать AI-ключи из UI (без доступа к переменным окружения) —
# иначе narrative/growth/ai-assistant/SEO-AI не работают без правки env.
_KEY_OVERRIDES: dict[str, str] = {}


def set_ai_keys(mapping: dict[str, str]) -> None:
    """Задать/обновить AI-ключи из БД (env-имена: OPENROUTER_API_KEY и т.п.)."""
    for k, v in (mapping or {}).items():
        if v:
            _KEY_OVERRIDES[k] = v
        else:
            _KEY_OVERRIDES.pop(k, None)


def _key(name: str) -> str:
    """Ключ: сначала override из БД, затем переменная окружения."""
    return (_KEY_OVERRIDES.get(name) or os.getenv(name, "")).strip()


@dataclass(frozen=True)
class AiProvider:
    name: str
    api_key: str
    base_url: str
    models: list[str]


# Groq: https://console.groq.com/docs/deprecations (free/developer tier).
_GROQ_REPLACEMENTS = {
    "llama-3.3-70b-versatile": "openai/gpt-oss-120b",
    "llama-3.1-8b-instant": "openai/gpt-oss-20b",
    "gemma2-9b-it": "openai/gpt-oss-20b",
    "qwen/qwen3.6-27b": "qwen/qwen3.8-27b",
}


def normalize_models(provider: str, models: list[str]) -> list[str]:
    """Актуальные уникальные идентификаторы, в том числе из старых env."""
    replacements = _GROQ_REPLACEMENTS if provider == "groq" else {}
    return list(dict.fromkeys(replacements.get(m, m) for m in models if m))


def _csv_env(name: str, default: str) -> list[str]:
    def _parse(raw_value: str) -> list[str]:
        parsed: list[str] = []
        for part in raw_value.split(","):
            value = part.strip()
            if value and value not in parsed:
                parsed.append(value)
        return parsed

    raw = os.getenv(name, default)
    values = _parse(raw)
    if values:
        return values
    return _parse(default)


def _provider(
    *,
    name: str,
    api_key: str,
    base_url: str,
    models: list[str],
) -> AiProvider | None:
    if not api_key or not models:
        return None
    return AiProvider(name=name, api_key=api_key, base_url=base_url, models=models)


def ai_missing_hint(what: str, *, admin: bool) -> str:
    """Что сказать, когда ИИ не подключён, — по роли того, кто читает.

    Ключи ИИ платформенные: их задаёт администратор платформы (/admin в боте).
    Владельцу совет «введите ключ в /admin» — тупик: такого меню у него нет,
    и он ищет то, чего не найдёт. Поэтому владелец читает, ЧЬЯ это настройка, а
    администратор — где именно она лежит. ``what`` — что именно не работает
    без ИИ, одной фразой («флот вступает в чат, но писать ему нечем»).
    """
    what = (what or "").strip().rstrip(".")
    if admin:
        return (f"Не задан ни один ключ ИИ: {what}. Задайте ключ Anthropic или "
                "провайдера (OpenRouter, Groq, Gemini) в боте: /admin → "
                "«🤖 AI-ключи (провайдеры)».")
    return (f"ИИ на платформе сейчас не подключён: {what}. Ключи ИИ задаёт "
            "администратор платформы, с вашей стороны настраивать нечего — "
            "сообщите ему. Как только ИИ подключат, всё заработает само.")


def configured_providers() -> list[AiProvider]:
    """Return providers in configured failover order."""
    providers: dict[str, AiProvider] = {}

    openrouter_key = _key("OPENROUTER_API_KEY")
    if openrouter_key:
        provider = _provider(
            name="openrouter",
            api_key=openrouter_key,
            base_url=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            models=_csv_env(
                "OPENROUTER_MODELS",
                ",".join(
                    [
                        os.getenv(
                            "OPENROUTER_MODEL", "google/gemini-2.0-flash-exp:free"
                        ),
                        "google/gemini-2.0-flash-exp:free",
                        # mistral-7b-instruct:free и llama-3.2-3b-instruct:free
                        # OpenRouter снял («404 No endpoints found»): каждый вызов
                        # тратил на них попытку. Снятые дальше подбираются из
                        # живого каталога (services/spintax_ai._live_free_models).
                    ]
                ),
            ),
        )
        if provider:
            providers["openrouter"] = provider

    # OpenAI — основной ключ платформы (OPENAI_API_KEY): его же используют другие
    # AI-функции (авто-ответы, ассистент). Без него sales-персона и прочие фичи на
    # configured_providers молча падали в fallback, хотя ключ задан.
    openai_key = _key("OPENAI_API_KEY")
    if openai_key:
        provider = _provider(
            name="openai",
            api_key=openai_key,
            base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            models=_csv_env(
                "OPENAI_MODELS",
                ",".join([os.getenv("OPENAI_MODEL", "gpt-4o-mini"), "gpt-4o-mini"]),
            ),
        )
        if provider:
            providers["openai"] = provider

    groq_key = _key("GROQ_API_KEY")
    if groq_key:
        provider = _provider(
            name="groq",
            api_key=groq_key,
            base_url=os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
            models=_csv_env(
                "GROQ_MODELS",
                ",".join(
                    [
                        os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
                        "openai/gpt-oss-20b",
                    ]
                ),
            ),
        )
        if provider:
            providers["groq"] = provider

    gemini_key = _key("GEMINI_API_KEY")
    if gemini_key:
        provider = _provider(
            name="gemini",
            api_key=gemini_key,
            base_url=os.getenv(
                "GEMINI_BASE_URL",
                "https://generativelanguage.googleapis.com/v1beta/openai/",
            ),
            models=_csv_env(
                "GEMINI_MODELS",
                ",".join(
                    [
                        os.getenv("GEMINI_MODEL", "gemini-2.0-flash"),
                        # gemini-1.5-flash Google снял (404 на каждый вызов):
                        # запасной — лёгкая модель того же поколения.
                        "gemini-2.0-flash-lite",
                    ]
                ),
            ),
        )
        if provider:
            providers["gemini"] = provider

    # Ollama — local/self-hosted LLM, no API key required.
    # Set OLLAMA_BASE_URL to your server, e.g. http://1.2.3.4:11434/v1
    ollama_url = os.getenv("OLLAMA_BASE_URL", "")
    if ollama_url:
        provider = _provider(
            name="ollama",
            api_key="ollama",  # Ollama ignores the key; non-empty to pass validation
            base_url=ollama_url.rstrip("/"),
            models=_csv_env(
                "OLLAMA_MODELS",
                os.getenv("OLLAMA_MODEL", "qwen2.5:7b"),
            ),
        )
        if provider:
            providers["ollama"] = provider

    default_order = (
        "ollama,openai,openrouter,groq,gemini"
        if "ollama" in providers
        else "openai,openrouter,groq,gemini"
    )
    order = _csv_env("AI_PROVIDER_ORDER", default_order)
    ordered = [providers[name] for name in order if name in providers]
    ordered.extend(
        provider for name, provider in providers.items() if provider not in ordered
    )
    # Старые переменные окружения переживают обновление приложения. Подменяем
    # снятые Groq-модели их действующими преемниками, сохраняя приоритеты.
    return [AiProvider(p.name, p.api_key, p.base_url,
                       normalize_models(p.name, p.models)) for p in ordered]


async def ping_providers(timeout: int = 8) -> list[dict]:
    """Live-пинг каждого настроенного провайдера (реюз в admin-статусе и в
    owner-эндпоинте mini-app). Возвращает [{name, ok, ms, reason}] в порядке
    failover: первым — Claude (основной путь ai_gateway), затем
    OpenAI-совместимые.

    ok=True только при успешном ответе (2xx). Раньше годился любой код ниже
    500, то есть отвергнутый ключ (401) и исчерпанный баланс (429)
    показывались владельцу как «работает». Не бросает — ошибки инкапсулированы
    в ok=False с русской причиной, чтобы UI показал честный статус.
    """
    import asyncio
    import time as _time

    import aiohttp

    from services import ai_claude

    providers = configured_providers()
    claude_on = ai_claude.enabled()
    if not providers and not claude_on:
        return []

    async def _one(p: "AiProvider") -> dict:
        t0 = _time.monotonic()
        try:
            async with aiohttp.ClientSession() as sess:
                async with sess.post(
                    f"{p.base_url}/chat/completions",
                    json={"model": p.models[0],
                          "messages": [{"role": "user", "content": "1+1=?"}],
                          "max_tokens": 5},
                    headers={"Authorization": f"Bearer {p.api_key}",
                             "Content-Type": "application/json"},
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    ok = 200 <= resp.status < 300
                    return {"name": p.name, "ok": ok,
                            "ms": int((_time.monotonic() - t0) * 1000),
                            "model": p.models[0],
                            "reason": "" if ok else ai_claude.status_reason(resp.status)}
        except Exception:
            return {"name": p.name, "ok": False,
                    "ms": int((_time.monotonic() - t0) * 1000),
                    "model": p.models[0], "reason": "нет связи с сервисом"}

    jobs = [_one(p) for p in providers]
    if claude_on:
        jobs.insert(0, ai_claude.ping(timeout=max(float(timeout), 15.0)))
    return list(await asyncio.gather(*jobs))
