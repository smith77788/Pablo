"""Бот Infragram — бизнес-бот («Чат-боты» Telegram Business) на каждом аккаунте.

ЗАЧЕМ (22.12.2026). Владелец просил, чтобы каждый аккаунт, подключённый к
Infragram, сразу ставил бота Infragram своим бизнес-ботом: тогда менеджер продаж
сможет вести переписку и сделки с клиентами аккаунта через Bot API
(business_message → ответ с business_connection_id), а не только через
постоянное MTProto-подключение слушателя (services/audience_listener), которое
держит сессию открытой часами.

КАК. Подключение аккаунта (database/repos/accounts.add_account) ставит операцию
`business_bot_connect` в общую очередь — как синхронизацию контактов. Исполнитель
(services/op_drivers/business_bot.py) по каждому аккаунту:
  • проверяет, что у бота включён бизнес-режим (getMe.can_connect_to_business) —
    иначе ни одному аккаунту запрос не шлём, причина одна на всех;
  • пропускает карантин, захватывает аккаунт единым арбитром op_worker;
  • смотрит Premium (чат-боты Telegram Business есть только у Premium) — без
    него запрос не шлём, а честно пишем «нужен Telegram Premium»;
  • account.updateConnectedBot с правом отвечать и читать, во всех личных чатах.
Итог по аккаунту — строка `account_business_bot` (статус, причина, когда) и
строка журнала операции. Telegram в ответ присылает боту business_connection —
bot/handlers/business_vault узнаёт в нём аккаунт флота и отмечает подключение
здесь же (`note_connection`), а не заводит Хранилище на чужой аккаунт.

Повтор безопасен: updateConnectedBot ставит заданное состояние, второго
подключения не бывает.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any

log = logging.getLogger(__name__)

OP_TYPE = "business_bot_connect"

CONNECTED = "connected"
PENDING = "pending"
NO_PREMIUM = "no_premium"
BOT_NOT_BUSINESS = "bot_not_business"
FLOOD = "flood"
DEFERRED = "deferred"
DISABLED = "disabled"
ERROR = "error"

# Подписи для карточки аккаунта и журнала — по-русски, на сервере.
TITLES = {
    CONNECTED: "Подключён",
    PENDING: "Подключается",
    NO_PREMIUM: "Нужен Telegram Premium",
    BOT_NOT_BUSINESS: "У бота не включён бизнес-режим",
    FLOOD: "Telegram попросил паузу",
    DEFERRED: "Отложено",
    DISABLED: "Отключён в Telegram",
    ERROR: "Не подключился",
}
_DEFAULT_REASON = {
    NO_PREMIUM: "Чат-боты Telegram Business доступны только аккаунтам с Telegram "
                "Premium. Аккаунт работает как раньше; после покупки Premium "
                "нажмите «Подключить ещё раз».",
    BOT_NOT_BUSINESS: "Бот Infragram пока не принимает подключения от бизнес-"
                      "аккаунтов: в @BotFather для него не включён Business Mode.",
    DISABLED: "Бота отключили в настройках Telegram для бизнеса на самом аккаунте.",
}
# Повтор из карточки имеет смысл везде, кроме «подключён» и «подключается».
_RETRYABLE = {NO_PREMIUM, BOT_NOT_BUSINESS, FLOOD, DEFERRED, DISABLED, ERROR}


def describe(row: dict | None) -> dict | None:
    """Блок «Бизнес-бот» для карточки аккаунта. None — подключения ещё не было."""
    if not row:
        return None
    status = str(row.get("status") or "")
    if status not in TITLES:
        status = ERROR
    at = row.get("updated_at")
    return {
        "status": status,
        "title": TITLES[status],
        "reason": row.get("reason") or _DEFAULT_REASON.get(status) or "",
        "connected": status == CONNECTED,
        "can_reply": bool(row.get("can_reply")),
        "can_retry": status in _RETRYABLE,
        "updated_at": at.isoformat() if hasattr(at, "isoformat") else None,
    }


async def get_status(pool, owner_id: int, acc_id: int) -> dict | None:
    row = await pool.fetchrow(
        """SELECT b.status, b.reason, b.can_reply, b.updated_at
             FROM account_business_bot b
             JOIN tg_accounts a ON a.id = b.account_id
            WHERE b.account_id=$1 AND a.owner_id=$2""", int(acc_id), int(owner_id))
    return dict(row) if row else None


async def set_status(pool, acc_id: int, status: str, reason: str | None = None,
                     *, can_reply: bool | None = None,
                     connection_id: str | None = None) -> None:
    await pool.execute(
        """INSERT INTO account_business_bot(account_id, status, reason, can_reply,
                                            connection_id, updated_at)
           VALUES ($1, $2, $3, COALESCE($4, FALSE), $5, now())
           ON CONFLICT (account_id) DO UPDATE SET
               status=EXCLUDED.status, reason=EXCLUDED.reason,
               can_reply=COALESCE($4, account_business_bot.can_reply),
               connection_id=COALESCE($5, account_business_bot.connection_id),
               updated_at=now()""",
        int(acc_id), status, (reason or None), can_reply, connection_id)


async def release_pending(pool, acc_ids: list[int], reason: str) -> None:
    """Операция остановилась раньше этих аккаунтов: «Подключается» не должно
    висеть вечно. Статус «ошибка» с причиной — их снова возьмёт кнопка
    «Подключить ко всем» и «Подключить ещё раз» в карточке."""
    ids = [int(i) for i in acc_ids]
    if not ids:
        return
    await pool.execute(
        """UPDATE account_business_bot SET status=$2, reason=$3, updated_at=now()
            WHERE account_id = ANY($1::int[]) AND status=$4""",
        ids, ERROR, reason, PENDING)


async def is_fleet_connection(pool, connection_id: str | None) -> bool:
    """Подключение уже известно как подключение аккаунта флота."""
    if not connection_id:
        return False
    return bool(await pool.fetchval(
        "SELECT 1 FROM account_business_bot WHERE connection_id=$1 LIMIT 1",
        str(connection_id)))


async def schedule(pool, owner_id: int, acc_ids: list[int], *,
                   label: str = "Подключение бота Infragram как бизнес-бота") -> int | None:
    """Поставить подключение в общую очередь. Сбой постановки не бросает."""
    ids = sorted({int(i) for i in acc_ids if i})
    if not ids:
        return None
    try:
        from services import operation_bus
        op_id = await operation_bus.submit(
            pool, int(owner_id), OP_TYPE, {"account_ids": ids},
            total_items=len(ids), label=label, bypass_plan_check=True)
    except Exception:
        log.warning("business_bot: не удалось поставить подключение owner=%s acc=%s",
                    owner_id, ids, exc_info=True)
        return None
    for acc_id in ids:
        try:
            await set_status(pool, acc_id, PENDING)
        except Exception:
            log.debug("business_bot: статус pending не записан acc=%s", acc_id)
    return op_id


async def schedule_for_new_account(pool, owner_id: int, acc_id: int) -> int | None:
    """Сразу после подключения аккаунта. Подключение аккаунта этого не ждёт."""
    return await schedule(pool, owner_id, [acc_id])


# Канарейка массового прогона: столько НЕОЖИДАННЫХ ошибок подряд (не «нет
# Premium», не пауза Telegram) — и операция останавливается, а не идёт по
# всему флоту с той же поломкой (services/op_drivers/business_bot.py).
CANARY_ERRORS = 3

# Кого подключает кнопка «Подключить ко всем» на экране «Аккаунты». Не трогаем:
# подключённых и тех, что уже в очереди; без Premium — Telegram откажет снова
# (повтор из карточки, когда Premium появится); «Отключён в Telegram» — бота
# сняли на самом аккаунте руками, массово это решение не перебиваем.
BULK_STATUSES = (ERROR, FLOOD, DEFERRED, BOT_NOT_BUSINESS)


async def bulk_summary(pool, owner_id: int) -> dict:
    """{active, to_connect, connected, no_premium, pending, ids} по флоту владельца."""
    rows = await pool.fetch(
        """SELECT a.id, b.status
             FROM tg_accounts a
             LEFT JOIN account_business_bot b ON b.account_id = a.id
            WHERE a.owner_id=$1 AND a.is_active IS TRUE
              AND COALESCE(a.session_str, '') <> ''
            ORDER BY a.id""", int(owner_id))
    ids = [int(r["id"]) for r in rows
           if r["status"] is None or r["status"] in BULK_STATUSES]
    count = lambda st: sum(1 for r in rows if r["status"] == st)  # noqa: E731
    return {"active": len(rows), "to_connect": len(ids), "connected": count(CONNECTED),
            "no_premium": count(NO_PREMIUM), "pending": count(PENDING), "ids": ids}


async def bot_identity(bot: Any) -> dict:
    """{username, business}: кого ставить в «Чат-боты» и включён ли бизнес-режим."""
    me = await bot.get_me()
    return {
        "id": getattr(me, "id", None),
        "username": getattr(me, "username", None) or "",
        # None — старый ответ без поля: не запрещаем, пусть ответит Telegram.
        "business": getattr(me, "can_connect_to_business", None) is not False,
    }


def _connect_request(bot_peer: Any) -> Any:
    """account.updateConnectedBot под установленную версию Telethon.

    Слой 200+ (Telethon ≥1.40) — права BusinessBotRights; старый слой — флаг
    can_reply. Право — отвечать и читать, без правки профиля, подарков и звёзд:
    менеджеру продаж больше не нужно. Получатели — все личные чаты (новые и
    существующие, контакты и нет): кому именно отвечать, решают настройки
    персоны (services/account_sales), а не подключение."""
    from telethon.tl.functions.account import UpdateConnectedBotRequest
    from telethon.tl.types import InputBusinessBotRecipients

    recipients = InputBusinessBotRecipients(
        existing_chats=True, new_chats=True, contacts=True, non_contacts=True)
    params = inspect.signature(UpdateConnectedBotRequest.__init__).parameters
    if "rights" in params:
        from telethon.tl.types import BusinessBotRights
        return UpdateConnectedBotRequest(
            bot=bot_peer, recipients=recipients,
            rights=BusinessBotRights(reply=True, read_messages=True))
    return UpdateConnectedBotRequest(bot=bot_peer, recipients=recipients, can_reply=True)


def classify_error(exc: BaseException) -> tuple[str, str, int]:
    """(статус, причина по-русски, секунды паузы) по ошибке Telegram."""
    name = type(exc).__name__
    text = str(exc) or ""
    upper = text.upper()
    secs = int(getattr(exc, "seconds", 0) or 0)
    if name == "PremiumAccountRequiredError" or "PREMIUM_ACCOUNT_REQUIRED" in upper:
        return NO_PREMIUM, _DEFAULT_REASON[NO_PREMIUM], 0
    if "BOT_BUSINESS_MISSING" in upper:
        return BOT_NOT_BUSINESS, _DEFAULT_REASON[BOT_NOT_BUSINESS], 0
    if "flood" in name.lower() or secs:
        secs = secs or 60
        return FLOOD, f"Telegram попросил паузу {secs} с. Подключим при повторе.", secs
    if name in {"UsernameNotOccupiedError", "UsernameInvalidError"}:
        return ERROR, "Telegram не нашёл бота Infragram по имени.", 0
    return ERROR, f"Telegram ответил ошибкой: {text[:160] or name}", 0


async def connect(session_str: str, acc: dict, bot_username: str) -> dict:
    """Поставить бота бизнес-ботом аккаунта. Не бросает.

    {status, reason, flood_wait}: CONNECTED, NO_PREMIUM (запрос не слали),
    BOT_NOT_BUSINESS, FLOOD, ERROR."""
    from services.account_manager import connect_client

    client = None
    try:
        client = await connect_client(session_str, acc, "business_bot")
        me = await asyncio.wait_for(client.get_me(), timeout=30)
        if me is not None and getattr(me, "premium", None) is False:
            return {"status": NO_PREMIUM, "reason": _DEFAULT_REASON[NO_PREMIUM],
                    "flood_wait": 0}
        peer = await asyncio.wait_for(
            client.get_input_entity(bot_username if bot_username.startswith("@")
                                    else f"@{bot_username}"), timeout=30)
        await asyncio.wait_for(client(_connect_request(peer)), timeout=45)
        return {"status": CONNECTED, "reason": "", "flood_wait": 0}
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        status, reason, secs = classify_error(exc)
        log.info("business_bot: acc=%s: %s (%s)", (acc or {}).get("id"), status,
                 type(exc).__name__)
        return {"status": status, "reason": reason, "flood_wait": secs}
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass


# ── Апдейт business_connection от Telegram ──────────────────────────────────

async def fleet_account_ids(pool, tg_user_id: int) -> list[int]:
    """Аккаунты флота с этой личностью Telegram — только если это НЕ сам
    пользователь Infragram.

    Личный аккаунт владельца (tg_user_id == owner_id) или любой, кто сам
    пользуется ботом (platform_users), остаётся в Хранилище, как было: его
    business_connection — это его собственное Хранилище. Остальные — аккаунты
    флота: их переписку в Хранилище под их же id никто не прочтёт, а
    уведомления бота ушли бы в чат самого аккаунта."""
    rows = await pool.fetch(
        """SELECT a.id FROM tg_accounts a
            WHERE a.tg_user_id=$1 AND a.owner_id<>$1
              AND NOT EXISTS (SELECT 1 FROM platform_users p WHERE p.user_id=$1)
            ORDER BY a.id""", int(tg_user_id))
    return [int(r["id"]) for r in rows]


async def note_connection(pool, tg_user_id: int, *, is_enabled: bool,
                          can_reply: bool, connection_id: str | None = None) -> list[int]:
    """Telegram подтвердил (или снял) подключение бота на аккаунте флота.

    Возвращает id аккаунтов, которым записали статус; пусто — это не аккаунт
    флота, и апдейт идёт в Хранилище как раньше."""
    ids = await fleet_account_ids(pool, tg_user_id)
    for acc_id in ids:
        if is_enabled:
            reason = "" if can_reply else (
                "Бот подключён без права отвечать — менеджер продаж не сможет "
                "писать клиентам. Включите право в настройках Telegram для бизнеса.")
            await set_status(pool, acc_id, CONNECTED, reason, can_reply=bool(can_reply),
                             connection_id=connection_id)
        else:
            await set_status(pool, acc_id, DISABLED, None, can_reply=False,
                             connection_id=connection_id)
    return ids
