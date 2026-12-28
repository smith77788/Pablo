"""One explicitly requested, public-vocabulary suggestion; never saves a draft."""
from __future__ import annotations

import re

from services.resource_lifecycle.store import LifecycleError

# No owner text in these public, fixed themes. Limited vocabulary is deliberate:
# a short neutral phrase, not an asserted fact or personalized recommendation.
_THEMES = {
    "general": ("новый", "тихий", "светлый", "добрый", "простой", "день", "утро", "момент", "путь", "взгляд"),
    "learning": ("новый", "ясный", "любопытный", "открытый", "простой", "вопрос", "урок", "знание", "поиск", "смысл"),
    "nature": ("тихий", "светлый", "зелёный", "свежий", "тёплый", "лес", "ветер", "дождь", "рассвет", "горизонт"),
    "creativity": ("новый", "яркий", "свободный", "лёгкий", "живой", "образ", "эскиз", "цвет", "ритм", "замысел"),
}
_NONCE = re.compile(r"[a-f0-9]{32}\Z")
_WORDS = re.compile(r"[А-Яа-яЁё]{1,20}( [А-Яа-яЁё]{1,20}){1,4}\Z")
_GLOBAL_CAP = 3
_UNAVAILABLE = "Подсказка ИИ недоступна; автоматического повтора не будет"


class AuthorizationDenied(Exception):
    """Existing signed/PIN response, never sent to or evaluated by the model."""
    def __init__(self, response):
        super().__init__("manual authorization denied")
        self.response = response


def public_prompt(theme: str) -> str | None:
    if type(theme) is not str or theme not in _THEMES:
        return None
    return ("Составь одну нейтральную фразу из 2–5 слов. Используй только слова из списка; "
            "ничего не добавляй, не используй знаки препинания. Список: " + ", ".join(_THEMES[theme]))


def validated_suggestion(theme: str, value) -> str | None:
    if (type(theme) is not str or theme not in _THEMES or type(value) is not str
            or len(value) > 80 or not _WORDS.fullmatch(value)):
        return None
    words = value.casefold().split(" ")
    vocabulary = _THEMES[theme]
    if (any(word not in vocabulary for word in words) or len(set(words)) != len(words)
            or not any(word in vocabulary[5:] for word in words)):
        return None
    return value


async def session_current(pool, owner_id: int, sid: str) -> bool:
    """DB-current owner-bound receipt in addition to cached session revocation."""
    try:
        active = await pool.fetchval("SELECT EXISTS(SELECT 1 FROM owner_sessions "
                                     "WHERE owner_id=$1 AND sid=$2 AND revoked_at IS NULL)", owner_id, sid)
        if type(active) is not bool:
            raise ValueError("invalid session receipt")
        return active
    except Exception:
        raise LifecycleError(_UNAVAILABLE, 503) from None


async def pin_required(pool, owner_id: int) -> bool:
    """Known no-PIN is allowed; unknown PIN state is not a no-PIN receipt."""
    try:
        row = await pool.fetchrow("SELECT (pin_hash IS NOT NULL) AS has_pin FROM owner_guard WHERE owner_id=$1",
                                  owner_id)
        if row is None:
            return False
        required = row["has_pin"]
        if type(required) is not bool:
            raise ValueError("invalid PIN state")
        return required
    except Exception:
        raise LifecycleError(_UNAVAILABLE, 503) from None


async def _reserve(pool, owner_id: int, nonce: str) -> None:
    """Consume a UTC-day claim atomically; never refund an ambiguous result."""
    if pool is None:
        raise LifecycleError(_UNAVAILABLE, 503)
    try:
        async with pool.acquire() as conn, conn.transaction():
            # Serialize this tiny manual-only lane across replicas and date boundaries.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('farm_manual_ai_claim_v1'))")
            day = await conn.fetchval("SELECT (clock_timestamp() AT TIME ZONE 'UTC')::date")
            # Bounded, old operational receipts only; no content is stored here.
            await conn.execute(
                "DELETE FROM farm_manual_ai_claims WHERE (owner_id,request_id) IN ("
                "SELECT owner_id,request_id FROM farm_manual_ai_claims WHERE day < $1::date-30 "
                "ORDER BY day LIMIT 100)", day)
            if await conn.fetchval("SELECT 1 FROM farm_manual_ai_claims WHERE owner_id=$1 AND request_id=$2",
                                   owner_id, nonce):
                raise LifecycleError("Этот запрос уже учтён; повтор не выполнен", 409)
            if await conn.fetchval("SELECT 1 FROM farm_manual_ai_claims WHERE owner_id=$1 AND day=$2",
                                   owner_id, day):
                raise LifecycleError("Дневная доля ручного ИИ исчерпана", 429)
            used = await conn.fetchval("SELECT count(*) FROM farm_manual_ai_claims WHERE day=$1", day)
            if type(used) is not int or used < 0:
                raise LifecycleError(_UNAVAILABLE, 503)
            if used >= _GLOBAL_CAP:
                raise LifecycleError("Общая дневная доля ручного ИИ исчерпана", 429)
            await conn.execute("INSERT INTO farm_manual_ai_claims(owner_id,request_id,day) VALUES($1,$2,$3)",
                               owner_id, nonce, day)
        # Only an acknowledged commit reaches the external boundary.
    except LifecycleError:
        raise
    except Exception:
        raise LifecycleError(_UNAVAILABLE, 503) from None


async def suggest(pool, owner_id: int, data: dict, *, authorize) -> dict:
    if (type(owner_id) is not int or not 0 < owner_id < 2**63
            or type(data) is not dict or set(data) != {"theme", "request_id"}):
        raise LifecycleError("Неверный формат ручного запроса")
    theme, nonce = data["theme"], data["request_id"]
    if public_prompt(theme) is None or type(nonce) is not str or not _NONCE.fullmatch(nonce):
        raise LifecycleError("Выберите общую тему и повторно откройте редактор")
    await authorize()
    await _reserve(pool, owner_id, nonce)
    # A consumed receipt is not authorization to proceed after a session change.
    await authorize()
    from services import ai_gateway
    try:
        value = await ai_gateway._complete_farm_manual_public(theme, authorize=authorize)
    except (AuthorizationDenied, LifecycleError):
        raise
    except Exception:
        raise LifecycleError(_UNAVAILABLE, 503) from None
    value = validated_suggestion(theme, value)
    if value is None:
        raise LifecycleError(_UNAVAILABLE, 503)
    return {"suggestion": value}
