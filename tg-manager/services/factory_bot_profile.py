"""Применять необязательные настройки только к своему зарегистрированному боту."""

from collections.abc import Mapping
from hmac import compare_digest

import aiohttp
import asyncpg

from services import bot_api, spintax_service
from services.spintax_engine.errors import SpintaxError
from services.token_vault import decrypt_token

_DB_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError)
_API_ERRORS = (aiohttp.ClientError, OSError, TimeoutError, ValueError)
_MAX_TEMPLATE = 4096
_MAX_BIGINT = (1 << 63) - 1
_BOT_NOT_VERIFIED = "Настройки не применены: не подтверждён свой активный бот."
_ECOSYSTEM_NOT_LINKED = "Не удалось привязать бота к выбранной экосистеме."


def _ecosystem_id(value: object) -> int | None:
    if isinstance(value, str) and len(value) <= 19 and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is int and 0 < value <= _MAX_BIGINT:
        return value
    return None


async def _link_factory_bot(pool, owner_id: int, bot_id: int, ecosystem_id: int) -> bool:
    # Обе проверки находятся в самой записи. Конфликт со своей привязкой
    # идемпотентен: роль существующей строки не меняется.
    return bool(await pool.fetchval(
        """INSERT INTO ecosystem_members (ecosystem_id, owner_id, object_type, object_id)
           SELECT e.id, e.owner_id, 'bot', b.bot_id
           FROM ecosystems e
           JOIN managed_bots b ON b.added_by=e.owner_id AND b.bot_id=$2
           WHERE e.owner_id=$1 AND e.id=$3 AND b.is_active AND b.deleted_at IS NULL
           FOR SHARE OF e, b
           ON CONFLICT (ecosystem_id, object_type, object_id) DO UPDATE
           SET owner_id=ecosystem_members.owner_id
           WHERE ecosystem_members.owner_id=EXCLUDED.owner_id
           RETURNING TRUE""",
        owner_id, bot_id, ecosystem_id,
    ))


async def apply_factory_bot_profile(
    pool, owner_id: int, bot_id: int, token: str, settings: Mapping | None, slot: int,
) -> list[str]:
    """Применить запрос к уже учтённому боту; вернуть безопасные предупреждения.

    Отсутствующий или пустой текст не стирает текущее описание. Ошибка одного
    поля не отменяет другое и не требует пересоздавать бота. Номер слота должен
    оставаться тем же, если обработчик повторяет тот же шаг.
    """
    if not settings:
        return []
    if not isinstance(settings, Mapping):
        return ["Настройки не применены: неверный формат."]
    try:
        prefix, sep, secret = token.partition(":")
    except AttributeError:
        return [_BOT_NOT_VERIFIED]
    if prefix != str(bot_id) or not sep or not secret:
        return [_BOT_NOT_VERIFIED]

    if not any(settings.get(key) not in (None, "") for key in ("description", "short_description", "ecosystem_id")):
        return []
    try:
        stored = await pool.fetchval(
            """SELECT token FROM managed_bots
               WHERE added_by=$1 AND bot_id=$2 AND is_active AND deleted_at IS NULL""",
            owner_id, bot_id,
        )
        current = decrypt_token(stored) if isinstance(stored, str) else None
        # Даже если вызывающий по ошибке передаст токен другого бота или
        # прежний токен, настройки не уйдут наружу.
        if not current or not compare_digest(current.encode(), token.encode()):
            return [_BOT_NOT_VERIFIED]
    except _DB_ERRORS:
        return [_BOT_NOT_VERIFIED]

    warnings: list[str] = []
    fields = (
        ("description", 512, "Описание", "setMyDescription"),
        ("short_description", 120, "Краткое описание", "setMyShortDescription"),
    )
    edits = []
    for idx, (key, limit, label, method) in enumerate(fields):
        source = settings.get(key)
        if source is None or (isinstance(source, str) and not source.strip()):
            continue
        if not isinstance(source, str) or len(source) > _MAX_TEMPLATE:
            warnings.append(f"{label} не применено: неверный шаблон.")
            continue
        try:
            rendered = spintax_service.expand_template(source, seed=2 * slot + idx).strip()[:limit].rstrip()
        except (SpintaxError, RecursionError, TypeError, ValueError):
            warnings.append(f"{label} не применено: неверный шаблон.")
            continue
        if rendered:
            edits.append((key, label, method, rendered))
        else:
            warnings.append(f"{label} не применено: шаблон дал пустой текст.")

    if edits:
        try:
            async with aiohttp.ClientSession() as session:
                limited = False
                for key, label, method, rendered in edits:
                    if limited:
                        warnings.append(f"{label} не отправлено: действует ограничение Telegram.")
                        continue
                    try:
                        response = await bot_api._call(session, current, method, **{key: rendered})
                    except _API_ERRORS:
                        response = {}
                    if response.get("ok") is not True:
                        limited = str(response.get("error_code")) == "429"
                        if limited:
                            warnings.append(f"{label} не применено: действует ограничение Telegram.")
                        else:
                            warnings.append(f"{label} не подтверждено Telegram.")
        except _API_ERRORS:
            warnings.append("Не удалось открыть соединение для оформления бота.")

    requested_ecosystem = settings.get("ecosystem_id")
    if requested_ecosystem not in (None, ""):
        target = _ecosystem_id(requested_ecosystem)
        try:
            linked = target is not None and await _link_factory_bot(pool, owner_id, bot_id, target)
        except _DB_ERRORS:
            linked = False
        if not linked:
            warnings.append(_ECOSYSTEM_NOT_LINKED)
    return warnings
