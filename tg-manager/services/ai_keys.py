"""Ключи ИИ-провайдеров платформы: одна точка для бота и мини-аппа.

Раньше ключи и паузы шлюза менялись только в боте («Админка» → «AI-ключи»),
а паузы по лимиту не снимались никак: пополнил администратор счёт или
заменил ключ — шлюз всё равно ждал до конца паузы. Владелец решил: всё
сначала доступно в мини-аппе. Здесь общий код для обоих мест:

  • ключ хранится в platform_settings зашифрованным (token_vault) и сразу
    подхватывается процессом (ai_providers.set_ai_keys), как делает бот;
  • новый ключ снимает паузы своего провайдера: прежняя пауза относилась
    к старому ключу или пустому счёту;
  • сами значения ключей наружу не отдаются и в журнал не пишутся —
    только «задан здесь / задан в настройках сервера / не задан».
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any

# (id, подпись, ключ platform_settings, имя переменной окружения).
PROVIDERS: list[tuple[str, str, str, str]] = [
    ("openai", "OpenAI (ChatGPT)", "ai_openai_key", "OPENAI_API_KEY"),
    ("anthropic", "Anthropic (Claude)", "ai_anthropic_key", "ANTHROPIC_API_KEY"),
    ("openrouter", "OpenRouter", "ai_openrouter_key", "OPENROUTER_API_KEY"),
    ("groq", "Groq", "ai_groq_key", "GROQ_API_KEY"),
    ("gemini", "Google Gemini", "ai_gemini_key", "GEMINI_API_KEY"),
    # Ещё два бесплатных провайдера (27.12.2026): у каждого своя дневная квота.
    ("sambanova", "SambaNova (бесплатно)", "ai_sambanova_key", "SAMBANOVA_API_KEY"),
    # Ключ Cloudflare вставляется одной строкой «номер_аккаунта:токен».
    ("cloudflare", "Cloudflare Workers AI (бесплатно)", "ai_cloudflare_key", "CLOUDFLARE_AI_KEY"),
]
AMBIENT_SETTING = "ai_anthropic_ambient"
log = logging.getLogger(__name__)
_env = os.getenv  # quality-gate: allow-env — есть ли ключ в настройках деплоя (сам ключ не читаем наружу)


def _env_has(name: str) -> bool:
    return bool((_env(name, "") or "").strip())

_LABELS = {p[0]: p[1] for p in PROVIDERS}
_KEY_RE = re.compile(r"^[\x21-\x7e]{10,500}$")


class AiKeyRefused(ValueError):
    """Понятная владельцу причина отказа (текст по-русски)."""


def meta(provider: str) -> tuple[str, str, str, str]:
    for p in PROVIDERS:
        if p[0] == provider:
            return p
    raise AiKeyRefused("Неизвестный провайдер ИИ")


def label(provider: str) -> str:
    return _LABELS.get(provider, provider)


def clean_key(raw: Any) -> str:
    """Ключ без пробелов по краям; мусор и куски текста — отказ, а не запись."""
    key = str(raw or "").strip()
    if not key:
        raise AiKeyRefused("Вставьте ключ")
    if not _KEY_RE.match(key):
        raise AiKeyRefused("Это не похоже на ключ: в нём не должно быть пробелов "
                        "и переносов строк, длина — от 10 символов")
    return key


def _active() -> set[str]:
    from services.ai_providers import configured_providers
    active = {p.name for p in configured_providers()}
    try:
        from services import ai_claude
        if ai_claude.enabled():
            active.add("anthropic")
    except Exception:
        log.debug("ai_keys: состояние Claude не прочитано", exc_info=True)
    return active


def _models() -> dict[str, str]:
    from services.ai_providers import configured_providers
    out = {p.name: (p.models[0] if p.models else "") for p in configured_providers()}
    try:
        from services import ai_claude
        out["anthropic"] = ai_claude.CHAT_MODEL
    except Exception:
        log.debug("ai_keys: модель Claude не прочитана", exc_info=True)
    return out


async def state(pool) -> dict:
    """Что видит администратор: провайдеры, паузы шлюза, запросы за сегодня."""
    from database import db

    from services import llm_gate

    active, models = _active(), _models()
    pauses = await llm_gate.active_pauses()
    rows = []
    for pid, plabel, skey, env in PROVIDERS:
        stored = bool(await db.get_platform_setting(pool, skey, ""))
        own = [p for p in pauses if llm_gate.pause_provider(p["key"]) == pid]
        rows.append({
            "id": pid, "label": plabel,
            "configured": pid in active,
            # Ключ задан здесь (в БД) или пришёл из настроек сервера (env):
            # удалить можно только первый, второй остаётся запасным.
            "stored": stored,
            "from_server": _env_has(env),
            "model": models.get(pid, "") if pid in active else "",
            "paused": [{"key": p["key"], "until": p["until"], "reason": p["reason"]}
                       for p in own],
        })
    try:
        usage = await llm_gate.usage_today()
    except Exception:
        log.warning("ai_keys: учёт запросов не прочитан", exc_info=True)
        usage = []
    return {
        "providers": rows,
        "ambient": bool(await db.get_platform_setting(pool, AMBIENT_SETTING, "")),
        "pauses": [{**p, "provider": llm_gate.pause_provider(p["key"]),
                    "label": label(llm_gate.pause_provider(p["key"]))} for p in pauses],
        "usage": [{"provider": u.get("provider"), "label": label(str(u.get("provider") or "")),
                   "calls": int(u.get("calls") or 0), "ok": int(u.get("ok") or 0),
                   "limited": int(u.get("limited") or 0)} for u in usage],
    }


async def save_key(pool, provider: str, raw: Any) -> int:
    """Сохранить ключ (зашифрованным) и снять паузы провайдера. → снято пауз."""
    from database import db

    from services import llm_gate
    from services.ai_providers import set_ai_keys
    from services.token_vault import encrypt_token

    pid, _label, skey, env = meta(provider)
    key = clean_key(raw)
    await db.set_platform_setting(pool, skey, encrypt_token(key))
    set_ai_keys({env: key})
    return await llm_gate.clear_pauses(pid, pool=pool)


async def delete_key(pool, provider: str) -> None:
    from database import db

    from services.ai_providers import set_ai_keys

    _pid, _label, skey, env = meta(provider)
    await db.set_platform_setting(pool, skey, "")
    set_ai_keys({env: ""})


async def set_ambient(pool, on: bool) -> None:
    """«Claude без ключа»: SDK сам берёт доступ из окружения сервера."""
    from database import db

    from services.ai_providers import set_ai_keys

    val = "1" if on else ""
    await db.set_platform_setting(pool, AMBIENT_SETTING, val)
    set_ai_keys({"ANTHROPIC_USE_AMBIENT": val})
