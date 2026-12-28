"""Родное «Приветствие» канала или группы Telegram — менять из Infragram.

ЗАЧЕМ. В Telegram (август 2026) у канала и группы появилось «Изменить →
Приветствие»: сообщение, которое Telegram сам показывает каждому новому
подписчику, и видит его только этот человек. Владелец (27.12.2026) хочет
менять его из списка каналов и сразу в нескольких каналах — например, в
каналах-дверях вместо постов.

КАК. В Bot API метода нет (есть только право `can_send_welcome_messages`),
приветствие меняется методами клиента `ephemeral.*` (слой 229+): сообщение
уходит с флагом `welcome` в канал, Telegram хранит его как шаблон. Поэтому
работает АККАУНТ флота, который ведёт канал (`managed_channels.acc_id`), так
же, как название и описание. Ему нужны права владельца или админа с правом
«Приветствие» (`manage_welcome_messages`).

Порядок замены: сначала новое, потом удаление старых по id. Наоборот при
сбое отправки канал остался бы совсем без приветствия.

Логика проверки текста — чистая; сетевые функции тонкие. Telethon старше
слоя 229 не знает `ephemeral.*`: тогда честная ошибка, а не падение.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any

log = logging.getLogger(__name__)

MAX_LEN = 4096
# Отказ, после которого остальные каналы пробовать бессмысленно.
NEED_UPDATE = ("Сервер не знает приветствий Telegram: нужна библиотека Telethon 1.45 или новее "
               "(слой 229+). Обновите зависимости и повторите")


def prepare(raw: Any) -> tuple[str, str]:
    """Текст владельца → (HTML для Telegram, ошибка). Разметка как у постов."""
    text = str(raw or "").strip()
    if not text:
        return "", "Введите текст приветствия"
    if len(text) > MAX_LEN:
        return "", f"Приветствие длиннее {MAX_LEN} символов"
    from services import post_format

    return post_format.to_telegram_html(text), ""


def ephemeral_api():
    """Модуль `telethon.tl.functions.ephemeral` или None (старый Telethon)."""
    try:
        from telethon.tl.functions import ephemeral
    except Exception:
        return None
    need = ("SendMessageRequest", "GetWelcomeMessagesRequest",
            "DeleteWelcomeMessageRequest", "DeleteAllWelcomeMessagesRequest")
    return ephemeral if all(hasattr(ephemeral, n) for n in need) else None


def build(cls, **kw):
    """Запрос с теми полями, что знает эта версия схемы (слои 229–240 различаются)."""
    params = inspect.signature(cls.__init__).parameters
    any_kw = any(p.kind is p.VAR_KEYWORD for p in params.values())
    return cls(**{k: v for k, v in kw.items() if (any_kw or k in params) and v is not None})


def error_ru(exc: BaseException) -> str:
    """Отказ Telegram на приветствие — по-русски."""
    name = type(exc).__name__
    text = str(exc).upper()
    if name == "FloodWaitError":
        return f"Флуд-лимит Telegram, подождите {getattr(exc, 'seconds', 0)} сек."
    if (name in ("ChatAdminRequiredError", "RightForbiddenError") or "ADMIN" in text
            or "RIGHT" in text or ("WELCOME" in text and "FORBIDDEN" in text)):
        return "У аккаунта канала нет права «Приветствие»: нужен владелец или админ с этим правом"
    if "MESSAGE_TOO_LONG" in text:
        return f"Приветствие длиннее {MAX_LEN} символов"
    if "LIMIT" in text or "TOO_MUCH" in text:
        return "Telegram не принял ещё одно приветствие: достигнут лимит сообщений приветствия"
    from services import channel_settings

    return channel_settings.error_ru(exc) or "Telegram отклонил приветствие"


def _receiver_rejected(exc: BaseException) -> bool:
    text = str(exc).upper()
    return any(k in text for k in ("RECEIVER", "USER_ID_INVALID", "INPUT_USER", "USER_INVALID"))


def _am():
    from services import account_manager

    return account_manager


def _tl():
    """Разбор HTML, случайный id и получатели — из Telethon (подменяется в тестах)."""
    from telethon.extensions import html as tl_html
    from telethon.helpers import generate_random_long
    from telethon.tl.types import InputUserEmpty, InputUserSelf

    return tl_html.parse, generate_random_long, (InputUserSelf(), InputUserEmpty())


async def _open(session_string: str, channel_id: int, acc: dict | None,
                access_hash: int, username: str):
    am = _am()
    client = am._make_client(session_string, acc)
    await asyncio.wait_for(client.connect(), timeout=am._CONNECT_TIMEOUT)
    peer = await am._resolve_managed_channel(client, channel_id, access_hash, username)
    return client, peer


async def _current_ids(client, peer, eph) -> list[int]:
    res = await asyncio.wait_for(
        client(build(eph.GetWelcomeMessagesRequest, peer=peer, hash=0)), timeout=_am()._OP_TIMEOUT)
    return [int(m.id) for m in (getattr(res, "messages", None) or [])]


async def set_welcome(session_string: str, channel_id: int, html_text: str, *,
                      acc: dict | None = None, access_hash: int = 0, username: str = "") -> str:
    """Поставить приветствие каналу. '' — успех, иначе причина по-русски."""
    eph = ephemeral_api()
    if eph is None:
        return NEED_UPDATE
    if not session_string:
        return "Сессия аккаунта недоступна"
    am = _am()
    parse, random_long, receivers = _tl()
    message, entities = parse(html_text)
    client = None
    try:
        client, peer = await _open(session_string, channel_id, acc, access_hash, username)
        try:
            old = await _current_ids(client, peer, eph)
        except Exception as e:
            log.info("channel_welcome: не прочитать текущее ch=%s: %s", channel_id, e)
            old = None
        last: BaseException | None = None
        # Шаблон приветствия хранится у составившего его админа; если сервер
        # хочет «никого», пробуем и так — схема поле получателя не объясняет.
        for receiver in receivers:
            try:
                await asyncio.wait_for(client(build(
                    eph.SendMessageRequest, welcome=True, peer=peer, receiver_id=receiver,
                    message=message, entities=entities or None,
                    random_id=random_long())), timeout=am._OP_TIMEOUT)
                last = None
                break
            except Exception as e:
                last = e
                if not _receiver_rejected(e):
                    break
        if last is not None:
            return error_ru(last)
        if old is None:
            # Старые не прочитались — снимаем все, кроме только что отправленного.
            fresh = await _current_ids(client, peer, eph)
            old = sorted(fresh)[:-1] if fresh else []
        for mid in old:
            try:
                await asyncio.wait_for(client(build(
                    eph.DeleteWelcomeMessageRequest, peer=peer, id=mid)), timeout=am._OP_TIMEOUT)
            except Exception as e:
                log.warning("channel_welcome: старое приветствие %s в %s не удалено: %s",
                            mid, channel_id, e)
        return ""
    except Exception as e:
        log.warning("channel_welcome.set ch=%s: %s", channel_id, e)
        return error_ru(e)
    finally:
        if client is not None:
            await am.safe_disconnect(client)


async def clear_welcome(session_string: str, channel_id: int, *, acc: dict | None = None,
                        access_hash: int = 0, username: str = "") -> str:
    """Выключить приветствие (удалить все его сообщения). '' — успех."""
    eph = ephemeral_api()
    if eph is None:
        return NEED_UPDATE
    if not session_string:
        return "Сессия аккаунта недоступна"
    am = _am()
    client = None
    try:
        client, peer = await _open(session_string, channel_id, acc, access_hash, username)
        await asyncio.wait_for(client(build(eph.DeleteAllWelcomeMessagesRequest, peer=peer)),
                               timeout=am._OP_TIMEOUT)
        return ""
    except Exception as e:
        log.warning("channel_welcome.clear ch=%s: %s", channel_id, e)
        return error_ru(e)
    finally:
        if client is not None:
            await am.safe_disconnect(client)


# ── Что поставлено (для списка и редактора) ────────────────────────────────

async def save_state(pool, owner_id: int, channel_id: int, text: str | None) -> None:
    """Запомнить, что приветствие поставлено (text) или выключено (None)."""
    await pool.execute(
        "INSERT INTO channel_welcome(owner_id, channel_id, text, enabled, updated_at) "
        "VALUES($1,$2,$3,$4,now()) ON CONFLICT (owner_id, channel_id) DO UPDATE "
        "SET text=COALESCE(EXCLUDED.text, channel_welcome.text), enabled=EXCLUDED.enabled, "
        "updated_at=now()",
        owner_id, channel_id, text, text is not None)


async def states(pool, owner_id: int) -> dict[int, dict]:
    rows = await pool.fetch(
        "SELECT channel_id, text, enabled, updated_at FROM channel_welcome WHERE owner_id=$1",
        owner_id)
    return {int(r["channel_id"]): {"on": bool(r["enabled"]), "text": r["text"] or "",
                                   "at": r["updated_at"].isoformat() if r["updated_at"] else None}
            for r in rows or ()}
