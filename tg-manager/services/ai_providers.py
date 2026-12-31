"""Provider selection for Infragram AI.

OpenRouter, Groq and Gemini expose OpenAI-compatible chat completions APIs, so
the assistant can keep one tool-calling path while rotating providers.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)

# Canonical route for catalogue and strict admission; the existing manual
# configuration default remains unchanged and is checked for equality in tests.
OPENROUTER_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"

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


# Модели-«рассуждатели» бесплатных провайдеров: без подсказки они тратят весь
# потолок ответа на рассуждения и отдают пустой текст. 27.12.2026 в журнале
# прода Groq gpt-oss-20b раз за разом давал ферме «пустой ответ»: бесплатный
# запрос сгорал впустую, а ферма шла дальше по цепочке. Рассуждения для
# коротких текстов (посты, реплики, выжимки) не нужны — выключаем или режем.
def extra_params(provider: str, model: str) -> dict:
    """Параметры запроса, которые модель понимает сверх OpenAI. ЧИСТАЯ.

    Пустой словарь — ничего не добавлять (другие провайдеры чужие поля
    отвергают с ошибкой 400)."""
    name = (provider or "").lower()
    low = (model or "").lower()
    if name == "groq" and "gpt-oss" in low:
        return {"reasoning_effort": "low", "include_reasoning": False}
    if name == "groq" and "qwen3" in low:
        return {"reasoning_effort": "none"}
    if name == "gemini" and "gemini-2.5-flash" in low:
        return {"reasoning_effort": "none"}
    return {}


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


# ── Бесплатные модели OpenRouter из живого каталога ─────────────────────────
# Раньше в работе была одна зашитая модель (google/gemini-2.0-flash-exp:free),
# которую OpenRouter давно снял: со свежим ключом ИИ всё равно не отвечал.
# Теперь список берётся у самого OpenRouter (GET /models) и обновляется раз в
# шесть часов: в работе ВСЕ бесплатные модели («…:free»), сильные семейства
# первыми, «думающие» последними (они тратят лимит ответа на рассуждения и
# обрывают текст). Модели из OPENROUTER_MODELS/OPENROUTER_MODEL, если заданы,
# идут перед каталогом.
_OR_DEFAULT = "google/gemini-2.0-flash-exp:free"
_OR_TTL_S = 6 * 3600.0
_OR_RETRY_S = 10 * 60.0
_OR_PREFER = ("deepseek", "llama-3.3", "qwen", "gemini", "mistral-small", "gemma")
_OR_LIVE: dict = {"models": [], "at": 0.0, "tried": 0.0, "key": ""}
_env = os.getenv  # quality-gate: allow-env — переменные OpenRouter, которые модуль читал и раньше


def rank_free_models(ids) -> list[str]:
    """Бесплатные модели каталога по порядку попыток. ЧИСТАЯ."""
    free = [i for i in dict.fromkeys(ids) if isinstance(i, str) and i.endswith(":free")]

    def rank(mid: str) -> tuple[int, str]:
        low = mid.lower()
        if any(k in low for k in ("-r1", "think", "reason", "qwq")):
            return len(_OR_PREFER) + 1, mid
        for n, key in enumerate(_OR_PREFER):
            if key in low:
                return n, mid
        return len(_OR_PREFER), mid

    return sorted(free, key=rank)


def free_text_models(catalog) -> list[str]:
    """Из ответа /models — бесплатные модели, которые отвечают текстом. ЧИСТАЯ."""
    ids = []
    for m in catalog or []:
        if not isinstance(m, dict):
            continue
        out = ((m.get("architecture") or {}).get("output_modalities")) or ["text"]
        if "text" in out:
            ids.append(m.get("id"))
    return rank_free_models(ids)



def zero_rate_text_catalog(catalog) -> list[str]:
    """Explicit zero-rate/text metadata only, not proof of an actual invoice."""
    from decimal import Decimal, InvalidOperation

    admitted = []
    for model in catalog if isinstance(catalog, list) and len(catalog) <= 4096 else []:
        if not isinstance(model, dict):
            continue
        architecture = model.get("architecture")
        pricing = model.get("pricing")
        if (not isinstance(architecture, dict)
                or not isinstance(architecture.get("output_modalities"), list)
                or "text" not in architecture["output_modalities"]
                or not isinstance(pricing, dict)
                or not {"prompt", "completion"} <= set(pricing)):
            continue
        try:
            if not all(type(v) in (str, int, float) and Decimal(str(v)).is_finite()
                       and Decimal(str(v)) == 0 for v in pricing.values()):
                continue
        except (InvalidOperation, ValueError):
            continue
        admitted.append(model)
    return free_text_models(admitted)


async def verified_va_free_text_models(provider) -> list[str]:
    """One bounded public catalogue GET on the canonical route; no key on the GET."""
    if provider.name != "openrouter" or provider.base_url not in (
            OPENROUTER_DEFAULT_BASE_URL, OPENROUTER_DEFAULT_BASE_URL + "/"):
        return []
    import json
    import aiohttp
    try:
        async with aiohttp.ClientSession(trust_env=False) as session:
            async with session.get(OPENROUTER_DEFAULT_BASE_URL + "/models",
                                   allow_redirects=False,
                                   timeout=aiohttp.ClientTimeout(total=8)) as response:
                if response.status != 200:
                    return []
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(body) + len(chunk) > 2 * 1024 * 1024:
                        return []
                    body.extend(chunk)
                data = json.loads(body)
                return zero_rate_text_catalog(data.get("data")) if isinstance(data, dict) else []
    except Exception:
        # Public metadata may be unavailable; no fallback to claimed free provider.
        return []


def openrouter_models() -> list[str]:
    explicit = [v for v in (_env("OPENROUTER_MODELS", ""), _env("OPENROUTER_MODEL", ""))
                if v.strip()]
    chosen = _csv_env("OPENROUTER_MODELS", ",".join(explicit)) if explicit else []
    live = list(_OR_LIVE["models"])
    models = list(dict.fromkeys(chosen + live))
    return models or [_OR_DEFAULT]


async def refresh_openrouter_models(*, force: bool = False, timeout: float = 10.0) -> list[str]:
    """Перечитать каталог OpenRouter (раз в 6 ч; после сбоя — не чаще раза в 10 мин).

    Никогда не бросает: каталог недоступен — остаётся прежний список.
    """
    key = _key("OPENROUTER_API_KEY")
    if not key:
        return []
    now = time.monotonic()
    fresh = _OR_LIVE["models"] and _OR_LIVE["key"] == key and now - _OR_LIVE["at"] < _OR_TTL_S
    if not force and (fresh or (_OR_LIVE["key"] == key and now - _OR_LIVE["tried"] < _OR_RETRY_S)):
        return list(_OR_LIVE["models"])
    _OR_LIVE["tried"], _OR_LIVE["key"] = now, key
    base = _env("OPENROUTER_BASE_URL", OPENROUTER_DEFAULT_BASE_URL).rstrip("/")
    try:
        import aiohttp
        async with aiohttp.ClientSession() as sess:
            async with sess.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"},
                                timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                if resp.status != 200:
                    log.warning("ИИ: каталог OpenRouter ответил %s", resp.status)
                    return list(_OR_LIVE["models"])
                data = await resp.json(content_type=None)
    except Exception as exc:  # noqa: BLE001 - каталог недоступен, работаем с прежним списком
        log.warning("ИИ: каталог OpenRouter недоступен — %s", type(exc).__name__)
        return list(_OR_LIVE["models"])
    models = free_text_models((data or {}).get("data") if isinstance(data, dict) else [])
    if models:
        _OR_LIVE["models"], _OR_LIVE["at"] = models, now
        log.info("ИИ: бесплатных моделей OpenRouter в работе: %d", len(models))
    return list(_OR_LIVE["models"])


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


def ai_missing_hint(what: str, *, admin: bool, local_only: bool = False) -> str:
    """Что сказать, когда ИИ не подключён, — по роли того, кто читает.

    Ключи ИИ платформенные: их задаёт администратор платформы (/admin в боте).
    Владельцу совет «введите ключ в /admin» — тупик: такого меню у него нет,
    и он ищет то, чего не найдёт. Поэтому владелец читает, ЧЬЯ это настройка, а
    администратор — где именно она лежит. ``what`` — что именно не работает
    без ИИ, одной фразой («флот вступает в чат, но писать ему нечем»).
    Для приватного пути local_only=True: не советуем внешние ключи и
    не обещаем, что подключение модели само возобновит действия.
    """
    what = (what or "").strip().rstrip(".")
    if local_only:
        if admin:
            return (f"{what}. Проверьте наличие подтверждённого локального пути; "
                    "внешние модели здесь не используются.")
        return (f"{what}. За проверку локального пути отвечает администратор платформы; "
                "с вашей стороны настраивать нечего.")
    if admin:
        return (f"Не задан ни один ключ ИИ: {what}. Задайте ключ Anthropic или "
                "провайдера (OpenRouter, Groq, Gemini) в боте: /admin → "
                "«🤖 AI-ключи (провайдеры)».")
    return (f"ИИ на платформе сейчас не подключён: {what}. Ключи ИИ задаёт "
            "администратор платформы, с вашей стороны настраивать нечего — "
            "сообщите ему. Как только ИИ подключат, всё заработает само.")


def cloudflare_credentials(raw: str, account_env: str = "") -> tuple[str, str]:
    """(номер аккаунта, токен) Cloudflare из «аккаунт:токен» или токена и
    отдельного номера. ЧИСТАЯ. Чего-то нет — пустые строки."""
    raw = (raw or "").strip()
    account = (account_env or "").strip()
    if ":" in raw:
        account, raw = (part.strip() for part in raw.split(":", 1))
    if not account or not raw:
        return "", ""
    return account, raw


def configured_providers() -> list[AiProvider]:
    """Return providers in configured failover order."""
    providers: dict[str, AiProvider] = {}

    openrouter_key = _key("OPENROUTER_API_KEY")
    if openrouter_key:
        provider = _provider(
            name="openrouter",
            api_key=openrouter_key,
            base_url=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            models=openrouter_models(),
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
                        # У Groq дневной лимит у каждой модели свой: третья
                        # модель — ещё один бесплатный дневной запас.
                        "qwen/qwen3.8-27b",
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
                        # Бесплатный дневной лимит Gemini считается по модели:
                        # каждая следующая — свой запас. Снятую модель шлюз
                        # запоминает и больше не пробует (llm_gate.note_retired).
                        "gemini-2.5-flash-lite",
                        "gemini-2.5-flash",
                    ]
                ),
            ),
        )
        if provider:
            providers["gemini"] = provider

    # SambaNova — бесплатный уровень без карты, OpenAI-совместимый. Лимит на
    # каждую модель свой (порядка 20 запросов в сутки), поэтому моделей несколько.
    sambanova_key = _key("SAMBANOVA_API_KEY")
    if sambanova_key:
        provider = _provider(
            name="sambanova",
            api_key=sambanova_key,
            base_url=_env("SAMBANOVA_BASE_URL", "https://api.sambanova.ai/v1"),
            models=_csv_env("SAMBANOVA_MODELS",
                            "Meta-Llama-3.3-70B-Instruct,DeepSeek-V3.1,gpt-oss-120b"),
        )
        if provider:
            providers["sambanova"] = provider

    # Cloudflare Workers AI — бесплатная дневная квота (10 000 «нейронов»).
    # Адрес содержит номер аккаунта, поэтому ключ можно задать одной строкой
    # «номер_аккаунта:токен» (так его и вставляют в мини-аппе), либо токен
    # отдельно и номер в CLOUDFLARE_ACCOUNT_ID.
    cf_account, cf_token = cloudflare_credentials(_key("CLOUDFLARE_AI_KEY"),
                                                  _env("CLOUDFLARE_ACCOUNT_ID", ""))
    if cf_account and cf_token:
        provider = _provider(
            name="cloudflare",
            api_key=cf_token,
            base_url=f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/ai/v1",
            models=_csv_env("CLOUDFLARE_MODELS",
                            "@cf/meta/llama-3.3-70b-instruct-fp8-fast"),
        )
        if provider:
            providers["cloudflare"] = provider

    # Ollama — local/self-hosted LLM, no API key required.
    # Set OLLAMA_BASE_URL to your server, e.g. http://1.2.3.4:11434/v1
    ollama_url = os.getenv("OLLAMA_BASE_URL", "")
    if ollama_url:
        provider = _provider(
            name="ollama",
            # Ollama ключ не проверяет; сервер llama.cpp (своя модель на
            # Railway) — проверяет, его ключ задаётся в OLLAMA_API_KEY.
            api_key=_env("OLLAMA_API_KEY", "").strip() or "ollama",
            base_url=ollama_url.rstrip("/"),
            models=_csv_env(
                "OLLAMA_MODELS",
                os.getenv("OLLAMA_MODEL", "qwen2.5:7b"),
            ),
        )
        if provider:
            providers["ollama"] = provider

    default_order = (
        "ollama,openai,openrouter,groq,gemini,cloudflare,sambanova"
        if "ollama" in providers
        else "openai,openrouter,groq,gemini,cloudflare,sambanova"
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

    await refresh_openrouter_models()
    providers = configured_providers()
    claude_on = ai_claude.enabled()
    if not providers and not claude_on:
        return []

    async def _one(p: "AiProvider") -> dict:
        t0 = _time.monotonic()
        # Самохостинг-модель (свой Ollama/llama.cpp) проверяем иначе: обычный пинг
        # /chat/completions на упавшем «своём ИИ» даёт только «нет связи», а
        # владельцу нужна причина — сервер не слушает наружу, модель не загружена
        # и т.п. (services/ollama_probe на базе проверки из Decepticon).
        if p.name == "ollama":
            from services import ollama_probe
            model = p.models[0] if p.models else ""
            ok, reason = await ollama_probe.check_self_hosted(
                p.base_url, model, api_key=p.api_key,
                reach_timeout=min(float(timeout), 5.0), show_timeout=float(timeout))
            return {"name": p.name, "ok": ok,
                    "ms": int((_time.monotonic() - t0) * 1000),
                    "model": model, "reason": reason}
        try:
            async with aiohttp.ClientSession() as sess:
                async with sess.post(
                    # Без rstrip у Gemini получалось «…/openai//chat/completions»:
                    # Google отвечал 404, и проверка писала «модель не найдена»,
                    # хотя настоящие вызовы (клиент openai склеивает адрес сам) шли.
                    f"{p.base_url.rstrip('/')}/chat/completions",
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
