"""Общее ядро разрешения цели жалобы/Strike — ОДНО место на весь продукт.

Зачем модуль существует. Разбор цели для жалобы («@username», «t.me/+HASH»,
«joinchat/HASH») раньше жил в ТРЁХ копиях: `reporter_engine` (массовая жалоба),
`account_manager.report_peer_deep_v2` (Strike) и `strike_engine` (проверка
доступности). Копии разъехались: приватные инвайт-ссылки резолвил только Strike,
а массовая жалоба падала на них с «Cannot find any entity» (операция #916).
Чтобы фикс в одном пути автоматически покрывал другой, разрешение цели сведено
сюда, и оба движка зовут этот код.

Инварианты:
  * Приватную группу по инвайт-ссылке нельзя отрепортить, не состоя в ней (у
    превью ChatInvite нет access_hash), поэтому для инвайтов СНАЧАЛА вступаем
    (ImportChatInvite — ответ несёт сам чат), а для уже состоящего аккаунта
    берём чат через CheckChatInvite.
  * Каждый запрос к Telegram — под `asyncio.wait_for` (половинно открытый сокет
    мёртвого прокси не возвращается никогда; храповик
    tests/test_no_unbounded_telegram_request.py).
  * Никаких `isinstance` по телетоновским типам — под заглушкой telethon из
    conftest они не классы; тип ответа различаем по наличию `.chat`.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from telethon.errors import FloodWaitError

from services.account_manager import normalize_telegram_join_ref

log = logging.getLogger(__name__)

# Щедрый потолок: живой Telegram отвечает за секунды, большее — мёртвый сокет.
_RESOLVE_TIMEOUT = 15.0


class ReportTargetUnresolvable(Exception):
    """Цель жалобы невозможно разрешить этим аккаунтом — с понятной причиной.

    Несётся наверх и становится честным ok=False с русским текстом (а не сырым
    английским «Cannot find any entity …»). retryable говорит, имеет ли смысл
    повтор другим/тем же аккаунтом.
    """

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.user_message = message
        self.retryable = retryable


async def resolve_invite_entity(
    client: Any, invite_hash: str, *, timeout: float = _RESOLVE_TIMEOUT
) -> tuple[Any, bool]:
    """Разрешить приватную инвайт-ссылку в сущность чата.

    Возвращает (entity, joined): joined=True, если аккаунт в результате состоит
    в группе (вступил сейчас или уже состоял). Бросает ReportTargetUnresolvable,
    когда отрепортить нельзя (ссылка просрочена/закрыта, или только превью).
    FloodWait пробрасывается наверх — его переждёт вызывающий.
    """
    from telethon.tl.functions.messages import (
        ImportChatInviteRequest,
        CheckChatInviteRequest,
    )

    # 1) Пытаемся вступить — ответ ImportChatInvite несёт сам чат с access_hash.
    try:
        res = await asyncio.wait_for(
            client(ImportChatInviteRequest(hash=invite_hash)), timeout=timeout)
        chats = getattr(res, "chats", None)
        if chats:
            entity = chats[0]
            # Обновляем сущность через InputChannel (id+access_hash): голый int-id
            # для супергрупп/каналов без access_hash в Telethon не резолвится.
            try:
                from telethon.tl.types import InputChannel
                ie = InputChannel(entity.id, getattr(entity, "access_hash", 0))
                entity = await asyncio.wait_for(client.get_entity(ie), timeout=timeout)
            except Exception as e:
                log.debug("resolve_invite: refresh from join failed: %s", e)
            return entity, True
    except FloodWaitError:
        raise
    except Exception as exc:
        up = str(exc).upper()
        if "INVITE_HASH_EXPIRED" in up or "INVITE_HASH_INVALID" in up:
            raise ReportTargetUnresolvable(
                "Инвайт-ссылка недействительна или просрочена — жалоба невозможна",
                retryable=False)
        if "INVITE_REQUEST_SENT" in up:
            raise ReportTargetUnresolvable(
                "Группа закрыта и требует одобрения на вступление — жалоба по "
                "ссылке невозможна", retryable=False)
        # Иначе (чаще всего «уже участник») — штатно идём к CheckChatInvite.
        log.debug("resolve_invite: import failed, trying check: %s", exc)

    # 2) Уже состоим или ImportChatInvite не дал чат — берём чат из CheckChatInvite.
    try:
        check = await asyncio.wait_for(
            client(CheckChatInviteRequest(hash=invite_hash)), timeout=timeout)
    except FloodWaitError:
        raise
    except Exception as exc:
        up = str(exc).upper()
        if "INVITE_HASH_EXPIRED" in up or "INVITE_HASH_INVALID" in up:
            raise ReportTargetUnresolvable(
                "Инвайт-ссылка недействительна или просрочена — жалоба невозможна",
                retryable=False)
        raise ReportTargetUnresolvable(
            "Не удалось разобрать инвайт-ссылку этим аккаунтом", retryable=True)

    # ChatInviteAlready/Peek несут .chat; ChatInvite (превью не-участника) — нет.
    # Тип различаем по наличию .chat, НЕ через isinstance (под заглушкой telethon
    # типы — не классы). `already` (нет поля expires) → точно состоим.
    chat = getattr(check, "chat", None)
    if chat is not None:
        already_member = not hasattr(check, "expires")
        return chat, already_member
    raise ReportTargetUnresolvable(
        "Аккаунт не состоит в приватной группе, а вступить по ссылке не удалось — "
        "жалоба по этой группе этим аккаунтом невозможна", retryable=False)


async def resolve_report_target(
    client: Any, target_ref: str, *, timeout: float = _RESOLVE_TIMEOUT,
    full_entity: bool = False
) -> tuple[Any, bool]:
    """Разрешить ЛЮБУЮ цель жалобы в сущность/InputPeer. Единая дверь.

    full_entity=True сохраняет полную сущность для потребителя, проверяющего
    её тип (Channel/User/Chat); остальные клиенты по-прежнему получают InputPeer.
    Возвращает (entity, joined). Для публичной цели joined=False (членство для
    резолва не требуется). Для приватной инвайт-ссылки — через
    resolve_invite_entity. FloodWait пробрасывается наверх.
    """
    ref_kind, ref_value = normalize_telegram_join_ref(target_ref)
    if ref_kind == "invite" and ref_value:
        return await resolve_invite_entity(client, ref_value, timeout=timeout)

    if full_entity:
        return await asyncio.wait_for(client.get_entity(target_ref), timeout=timeout), False

    # Публичная цель: get_input_entity отвечает из кэша без сетевого запроса,
    # когда аккаунт цель уже видел; на промахе — полное get_entity (резолвит
    # по ResolveUsername не виденные раньше @username/ссылки).
    try:
        ent = await asyncio.wait_for(
            client.get_input_entity(target_ref), timeout=timeout)
        return ent, False
    except FloodWaitError:
        raise
    except Exception:
        ent = await asyncio.wait_for(client.get_entity(target_ref), timeout=timeout)
        return ent, False
