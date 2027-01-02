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
  • Premium заранее НЕ проверяет: бизнес-бота можно подключить и аккаунту без
    Premium (владелец, 23.12.2026). Если Telegram всё же откажет
    (PREMIUM_ACCOUNT_REQUIRED), статус «Нужен Telegram Premium» ставится по его
    ответу, а не по догадке;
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
OFF = "off"  # отключил сам владелец кнопкой в карточке аккаунта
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
    OFF: "Отключён в Infragram",
    ERROR: "Не подключился",
}
_DEFAULT_REASON = {
    NO_PREMIUM: "Telegram ответил, что этому аккаунту для подключения нужен "
                "Telegram Premium. Аккаунт работает как раньше; можно нажать "
                "«Подключить ещё раз».",
    BOT_NOT_BUSINESS: "Бот Infragram пока не принимает подключения от бизнес-"
                      "аккаунтов: в @BotFather для него не включён Business Mode. "
                      "Включается так: @BotFather → /mybots → бот Infragram → Bot "
                      "Settings → Business Mode → Turn on. После этого аккаунты "
                      "подключатся сами в течение получаса.",
    DISABLED: "Бота отключили в настройках Telegram для бизнеса на самом аккаунте.",
    OFF: "Вы отключили бота на этом аккаунте: менеджер продаж здесь клиентам не "
         "отвечает. «Подключить снова» вернёт его.",
}
# Повтор из карточки имеет смысл везде, кроме «подключён» и «подключается».
_RETRYABLE = {NO_PREMIUM, BOT_NOT_BUSINESS, FLOOD, DEFERRED, DISABLED, OFF, ERROR}

# Кого видит бот на аккаунте (получатели account.updateConnectedBot). Категории
# Telegram складываются: «только незнакомые» — одни не-контакты, и личную
# переписку владельца аккаунта с его контактами бот не получает вовсе — это
# защита на стороне Telegram, а не фильтр у нас.
SCOPE_ALL = "all"
SCOPE_STRANGERS = "strangers"
SCOPE_NEW = "new"
SCOPES = {
    SCOPE_ALL: "Все личные чаты",
    SCOPE_STRANGERS: "Только не из контактов",
    SCOPE_NEW: "Только новые чаты",
}

# Права бизнес-бота по-русски (Bot API BusinessBotRights). Менеджеру продаж
# нужно только отвечать и читать: остальное — лишнее, и карточка о нём говорит.
RIGHT_TITLES = {
    "can_reply": "отвечать",
    "can_read_messages": "читать сообщения",
    "can_delete_sent_messages": "удалять свои сообщения",
    "can_delete_all_messages": "удалять любые сообщения",
    "can_edit_name": "менять имя",
    "can_edit_bio": "менять описание",
    "can_edit_profile_photo": "менять фото",
    "can_edit_username": "менять username",
    "can_change_gift_settings": "настройки подарков",
    "can_view_gifts_and_stars": "видеть подарки и звёзды",
    "can_convert_gifts_to_stars": "обменивать подарки на звёзды",
    "can_transfer_and_upgrade_gifts": "передавать подарки",
    "can_transfer_stars": "переводить звёзды",
    "can_manage_stories": "публиковать истории",
}
NEEDED_RIGHTS = ("can_reply", "can_read_messages")


def rights_view(rights: Any) -> tuple[list[str], list[str]]:
    """(нужные права, лишние права) по-русски из снимка прав. ЧИСТАЯ."""
    if isinstance(rights, str):
        try:
            import json
            rights = json.loads(rights)
        except ValueError:
            rights = None
    if not isinstance(rights, dict):
        return [], []
    on = [k for k, title in RIGHT_TITLES.items() if rights.get(k) is True]
    return ([RIGHT_TITLES[k] for k in on if k in NEEDED_RIGHTS],
            [RIGHT_TITLES[k] for k in on if k not in NEEDED_RIGHTS])


def describe(row: dict | None) -> dict | None:
    """Блок «Бизнес-бот» для карточки аккаунта. None — подключения ещё не было."""
    if not row:
        return None
    status = str(row.get("status") or "")
    if status not in TITLES:
        status = ERROR
    at = row.get("updated_at")
    scope = row.get("scope") if row.get("scope") in SCOPES else SCOPE_ALL
    rights, extra = rights_view(row.get("rights"))
    return {
        "status": status,
        "title": TITLES[status],
        "reason": row.get("reason") or _DEFAULT_REASON.get(status) or "",
        "connected": status == CONNECTED,
        "can_reply": bool(row.get("can_reply")),
        "can_retry": status in _RETRYABLE,
        "can_disconnect": status == CONNECTED,
        "scope": scope,
        "scope_title": SCOPES[scope],
        "scopes": [{"key": k, "title": t} for k, t in SCOPES.items()],
        "rights": rights,
        "extra_rights": extra,
        "updated_at": at.isoformat() if hasattr(at, "isoformat") else None,
    }


async def get_status(pool, owner_id: int, acc_id: int) -> dict | None:
    row = await pool.fetchrow(
        """SELECT b.status, b.reason, b.can_reply, b.updated_at, b.scope, b.rights
             FROM account_business_bot b
             JOIN tg_accounts a ON a.id = b.account_id
            WHERE b.account_id=$1 AND a.owner_id=$2""", int(acc_id), int(owner_id))
    return dict(row) if row else None


# Самовосстановление: что повторяем без кнопки и через сколько. Пауза Telegram
# — не раньше, чем он сам попросил; карантин — через час; неожиданный сбой —
# с растущим интервалом. «Нужен Premium» — раз в сутки: так бывает, что Telegram
# отказывает свежему аккаунту, а через день принимает. Попыток не больше
# MAX_AUTO_ATTEMPTS: дальше статус ждёт человека («Подключить ещё раз»), а не
# долбит Telegram бесконечно. Бизнес-режим бота, «отключён руками» и «подключён»
# сами не повторяются (первый повторяет сторож по getMe, см. run).
MAX_AUTO_ATTEMPTS = 3
_RETRY_BASE_S = {FLOOD: 600, DEFERRED: 3600, ERROR: 3600, NO_PREMIUM: 86400}


def retry_delay_s(status: str, attempts: int, flood_wait: int = 0) -> int | None:
    """Через сколько секунд повторить сам; None — сам не повторяем. ЧИСТАЯ.

    attempts — сколько неудачных попыток уже было, включая эту."""
    base = _RETRY_BASE_S.get(status)
    if base is None or attempts > MAX_AUTO_ATTEMPTS:
        return None
    delay = base * (4 ** max(0, attempts - 1)) if status == ERROR else base
    if status == FLOOD:
        delay = max(delay, int(flood_wait or 0) + 60)
    return min(int(delay), 3 * 86400)


async def set_status(pool, acc_id: int, status: str, reason: str | None = None,
                     *, can_reply: bool | None = None,
                     connection_id: str | None = None, flood_wait: int = 0) -> None:
    """Записать статус аккаунта. Неудачный исход считает попытку и, если её
    стоит повторить, ставит retry_at (самовосстановление, см. run)."""
    attempts = 0
    retry_s = None
    if status in _RETRY_BASE_S:
        prev = await pool.fetchval(
            "SELECT attempts FROM account_business_bot WHERE account_id=$1", int(acc_id))
        attempts = int(prev or 0) + 1
        retry_s = retry_delay_s(status, attempts, flood_wait)
    keep = status in (PENDING, DISABLED, OFF)  # промежуточный/ручной — счётчик не трогаем
    await pool.execute(
        """INSERT INTO account_business_bot(account_id, status, reason, can_reply,
                                            connection_id, attempts, retry_at, updated_at)
           VALUES ($1, $2, $3, COALESCE($4, FALSE), $5, $6,
                   CASE WHEN $7::int IS NULL THEN NULL
                        ELSE now() + make_interval(secs => $7::int) END, now())
           ON CONFLICT (account_id) DO UPDATE SET
               status=EXCLUDED.status, reason=EXCLUDED.reason,
               can_reply=COALESCE($4, account_business_bot.can_reply),
               connection_id=COALESCE($5, account_business_bot.connection_id),
               attempts=CASE WHEN $8 THEN account_business_bot.attempts ELSE EXCLUDED.attempts END,
               retry_at=CASE WHEN $8 THEN account_business_bot.retry_at
                             ELSE EXCLUDED.retry_at END,
               updated_at=now()""",
        int(acc_id), status, (reason or None), can_reply, connection_id,
        attempts, retry_s, keep)


async def remember_identity(pool, tg_user_id: int | None,
                            connection_id: str | None = None) -> None:
    """Infragram поставил бота бизнес-ботом этой личности Telegram.

    Запись НЕ уходит вместе с аккаунтом: удалили аккаунт из Infragram — бот на
    самом аккаунте остаётся, и его переписка не должна стать чьим-то
    Хранилищем (vault_service.upsert_connection, recover_connection)."""
    if not tg_user_id:
        return
    await pool.execute(
        """INSERT INTO business_bot_identities(tg_user_id, connection_id)
           VALUES ($1, $2)
           ON CONFLICT (tg_user_id) DO UPDATE SET
               connection_id=COALESCE($2, business_bot_identities.connection_id),
               last_seen_at=now()""",
        int(tg_user_id), connection_id)


async def is_fleet_identity(pool, tg_user_id: int | None) -> bool:
    """Эта личность Telegram получила бота от Infragram как аккаунт флота и сама
    ботом не пользуется. Тогда её бизнес-подключение — не Хранилище, даже если
    аккаунта в Infragram уже нет."""
    if not tg_user_id:
        return False
    return bool(await pool.fetchval(
        """SELECT 1 FROM business_bot_identities i
            WHERE i.tg_user_id=$1
              AND NOT EXISTS (SELECT 1 FROM platform_users p WHERE p.user_id=$1)""",
        int(tg_user_id)))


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
    """Подключение уже известно как подключение аккаунта флота (в том числе
    аккаунта, которого в Infragram уже нет)."""
    if not connection_id:
        return False
    return bool(await pool.fetchval(
        """SELECT 1 FROM account_business_bot WHERE connection_id=$1
           UNION ALL
           SELECT 1 FROM business_bot_identities i WHERE i.connection_id=$1
              AND NOT EXISTS (SELECT 1 FROM platform_users p WHERE p.user_id=i.tg_user_id)
           LIMIT 1""",
        str(connection_id)))


ACTION_OFF = "off"


async def schedule(pool, owner_id: int, acc_ids: list[int], *,
                   label: str = "Подключение бота Infragram как бизнес-бота",
                   action: str | None = None) -> int | None:
    """Поставить подключение (или, с action=off, отключение) в общую очередь.
    Сбой постановки не бросает."""
    ids = sorted({int(i) for i in acc_ids if i})
    if not ids:
        return None
    params: dict = {"account_ids": ids}
    if action == ACTION_OFF:
        params["action"] = ACTION_OFF
    try:
        from services import operation_bus
        op_id = await operation_bus.submit(
            pool, int(owner_id), OP_TYPE, params,
            total_items=len(ids), label=label, bypass_plan_check=True)
    except Exception:
        log.warning("business_bot: не удалось поставить подключение owner=%s acc=%s",
                    owner_id, ids, exc_info=True)
        return None
    if action == ACTION_OFF:
        return op_id  # «Подключается» здесь неправда: карточка держит прежний статус
    for acc_id in ids:
        try:
            await set_status(pool, acc_id, PENDING)
        except Exception:
            log.debug("business_bot: статус pending не записан acc=%s", acc_id)
    return op_id


async def schedule_for_new_account(pool, owner_id: int, acc_id: int) -> int | None:
    """Сразу после подключения аккаунта. Подключение аккаунта этого не ждёт."""
    return await schedule(pool, owner_id, [acc_id])


async def schedule_if_not_connected(pool, owner_id: int, acc_id: int) -> int | None:
    """Переимпорт аккаунта (новая сессия): подключить, если бот ещё не стоит.

    Аккаунт, добавленный до 22.12.2026 и переподключённый сейчас, иначе так и
    остался бы без бизнес-бота. Подключённый, стоящий в очереди и снятый на
    аккаунте руками не трогаем."""
    try:
        st = await pool.fetchval(
            "SELECT status FROM account_business_bot WHERE account_id=$1", int(acc_id))
    except Exception:
        log.debug("business_bot: статус не прочитан acc=%s", acc_id)
        return None
    if st in (CONNECTED, PENDING, DISABLED, OFF):
        return None
    return await schedule(pool, owner_id, [acc_id])


# Канарейка массового прогона: столько НЕОЖИДАННЫХ ошибок подряд (не «нет
# Premium», не пауза Telegram) — и операция останавливается, а не идёт по
# всему флоту с той же поломкой (services/op_drivers/business_bot.py).
CANARY_ERRORS = 3

# Кого подключает кнопка «Подключить ко всем» на экране «Аккаунты». Не трогаем:
# подключённых и тех, что уже в очереди; «Отключён в Telegram» — бота сняли на
# самом аккаунте руками, массово это решение не перебиваем. «Нужен Premium»
# берём: до 23.12.2026 его ставила наша догадка по флагу Premium, а не отказ
# Telegram, и бизнес-бот подключается и без Premium.
BULK_STATUSES = (ERROR, FLOOD, DEFERRED, BOT_NOT_BUSINESS, NO_PREMIUM)


async def bulk_summary(pool, owner_id: int) -> dict:
    """{active, to_connect, connected, no_premium, pending, bot_not_business,
    disabled, failed, ids} по флоту владельца."""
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
            "no_premium": count(NO_PREMIUM), "pending": count(PENDING),
            "bot_not_business": count(BOT_NOT_BUSINESS),
            "disabled": count(DISABLED) + count(OFF),
            "failed": count(ERROR) + count(FLOOD) + count(DEFERRED),
            "ids": ids}


async def bot_identity(bot: Any) -> dict:
    """{username, business}: кого ставить в «Чат-боты» и включён ли бизнес-режим."""
    me = await bot.get_me()
    return {
        "id": getattr(me, "id", None),
        "username": getattr(me, "username", None) or "",
        # None — старый ответ без поля: не запрещаем, пусть ответит Telegram.
        "business": getattr(me, "can_connect_to_business", None) is not False,
    }


def recipients_for(scope: str | None) -> dict:
    """Флаги InputBusinessBotRecipients для «кого видит бот». ЧИСТАЯ."""
    if scope == SCOPE_STRANGERS:
        return {"non_contacts": True}
    if scope == SCOPE_NEW:
        return {"new_chats": True}
    return {"existing_chats": True, "new_chats": True, "contacts": True, "non_contacts": True}


def _connect_request(bot_peer: Any, scope: str | None = None, *, deleted: bool = False) -> Any:
    """account.updateConnectedBot под установленную версию Telethon.

    Слой 200+ (Telethon ≥1.40) — права BusinessBotRights; старый слой — флаг
    can_reply. Право — отвечать и читать, без правки профиля, подарков и звёзд:
    менеджеру продаж больше не нужно. Получатели — по выбору владельца в
    карточке (recipients_for): по умолчанию все личные чаты, а кому именно
    отвечать, решают настройки персоны (services/account_sales). deleted —
    снять бота с аккаунта (кнопка «Отключить»)."""
    from telethon.tl.functions.account import UpdateConnectedBotRequest
    from telethon.tl.types import InputBusinessBotRecipients

    recipients = InputBusinessBotRecipients(**recipients_for(scope))
    params = inspect.signature(UpdateConnectedBotRequest.__init__).parameters
    if deleted:
        return UpdateConnectedBotRequest(bot=bot_peer, recipients=recipients, deleted=True)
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


async def connect(session_str: str, acc: dict, bot_username: str, *,
                  scope: str | None = None, deleted: bool = False) -> dict:
    """Поставить бота бизнес-ботом аккаунта (deleted — снять). Не бросает.

    {status, reason, flood_wait}: CONNECTED (для снятия — OFF), NO_PREMIUM (так
    ответил Telegram), BOT_NOT_BUSINESS, FLOOD, ERROR."""
    from services.account_manager import connect_client

    client = None
    try:
        client = await connect_client(session_str, acc, "business_bot")
        peer = await asyncio.wait_for(
            client.get_input_entity(bot_username if bot_username.startswith("@")
                                    else f"@{bot_username}"), timeout=30)
        await asyncio.wait_for(
            client(_connect_request(peer, scope, deleted=deleted)), timeout=45)
        return {"status": OFF if deleted else CONNECTED, "reason": "", "flood_wait": 0}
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
                          can_reply: bool, connection_id: str | None = None,
                          rights: dict | None = None) -> list[int]:
    """Telegram подтвердил (или снял) подключение бота на аккаунте флота.

    Возвращает id аккаунтов, которым записали статус; пусто — это не аккаунт
    флота, и апдейт идёт в Хранилище как раньше."""
    ids = await fleet_account_ids(pool, tg_user_id)
    if ids and is_enabled:
        await remember_identity(pool, tg_user_id, connection_id)
    for acc_id in ids:
        await apply_truth(pool, acc_id, enabled=is_enabled, can_reply=can_reply,
                          connection_id=connection_id, rights=rights)
    return ids


def alert_for(prev_status: str | None, prev_can_reply: bool,
              enabled: bool, can_reply: bool) -> str | None:
    """Тревога владельцу по смене состояния подключения. ЧИСТАЯ.

    Только из «Подключён»: бота сняли на самом аккаунте → off; отняли право
    отвечать, которое было → no_reply. Отключение кнопкой в Infragram (OFF)
    и первое подключение тревог не дают."""
    if prev_status != CONNECTED:
        return None
    if not enabled:
        return "off"
    if prev_can_reply and not can_reply:
        return "no_reply"
    return None


async def apply_truth(pool, acc_id: int, *, enabled: bool, can_reply: bool,
                      connection_id: str | None = None, rights: dict | None = None) -> str | None:
    """Записать, что Telegram говорит о подключении бота (апдейт
    business_connection или сверка). → тревога, поставленная владельцу, или None."""
    prev = await pool.fetchrow(
        "SELECT status, can_reply FROM account_business_bot WHERE account_id=$1", int(acc_id))
    prev_status = prev["status"] if prev else None
    alert = alert_for(prev_status, bool(prev and prev["can_reply"]), enabled, can_reply)
    if enabled:
        reason = "" if can_reply else (
            "Бот подключён без права отвечать — менеджер продаж не сможет "
            "писать клиентам. Включите право в настройках Telegram для бизнеса.")
        await set_status(pool, acc_id, CONNECTED, reason, can_reply=bool(can_reply),
                         connection_id=connection_id)
    else:
        # Отключили кнопкой в Infragram — так и пишем, а не «отключили в Telegram».
        await set_status(pool, acc_id, OFF if prev_status == OFF else DISABLED, None,
                         can_reply=False, connection_id=connection_id)
    import json
    await pool.execute(
        """UPDATE account_business_bot
              SET rights=COALESCE($2::jsonb, rights), checked_at=now(),
                  alert=COALESCE($3, alert)
            WHERE account_id=$1""",
        int(acc_id), json.dumps(rights) if isinstance(rights, dict) else None, alert)
    return alert


# ── Самовосстановление ───────────────────────────────────────────────────────
#
# Без него каждый неуспех был навсегда: пауза Telegram, карантин, сетевой сбой
# и выключенный бизнес-режим бота оставляли аккаунт без бизнес-бота, пока
# владелец сам не нажмёт кнопку (статус «залипал» — класс багов №7 протокола).

SWEEP_EVERY_S = 15 * 60
_SWEEP_BATCH = 200


async def due_retries(pool) -> dict[int, list[int]]:
    """{owner_id: [account_id…]} — кого пора подключить повторно."""
    rows = await pool.fetch(
        """SELECT a.owner_id, a.id
             FROM account_business_bot b
             JOIN tg_accounts a ON a.id = b.account_id
            WHERE b.retry_at IS NOT NULL AND b.retry_at <= now()
              AND b.status = ANY($1::text[])
              AND a.is_active IS TRUE AND COALESCE(a.session_str, '') <> ''
            ORDER BY b.retry_at
            LIMIT $2""", list(_RETRY_BASE_S), _SWEEP_BATCH)
    out: dict[int, list[int]] = {}
    for r in rows:
        out.setdefault(int(r["owner_id"]), []).append(int(r["id"]))
    return out


async def waiting_for_business_mode(pool) -> dict[int, list[int]]:
    """{owner_id: [account_id…]} со статусом «у бота не включён бизнес-режим»."""
    rows = await pool.fetch(
        """SELECT a.owner_id, a.id
             FROM account_business_bot b
             JOIN tg_accounts a ON a.id = b.account_id
            WHERE b.status=$1 AND a.is_active IS TRUE
              AND COALESCE(a.session_str, '') <> ''
            ORDER BY b.updated_at LIMIT $2""", BOT_NOT_BUSINESS, _SWEEP_BATCH)
    out: dict[int, list[int]] = {}
    for r in rows:
        out.setdefault(int(r["owner_id"]), []).append(int(r["id"]))
    return out


async def sweep_once(pool, bot) -> int:
    """Один проход: поставить повторы, которым пришло время. → сколько аккаунтов."""
    total = 0
    for owner_id, ids in (await due_retries(pool)).items():
        if await schedule(pool, owner_id, ids,
                          label=f"Повторное подключение бизнес-бота: {len(ids)}"):
            total += len(ids)
    waiting = await waiting_for_business_mode(pool)
    if waiting:
        try:
            ident = await bot_identity(bot)
        except Exception:
            ident = {"business": False}
        if ident.get("business"):
            for owner_id, ids in waiting.items():
                if await schedule(pool, owner_id, ids,
                                  label="Подключение бизнес-бота: бизнес-режим включён"):
                    total += len(ids)
    return total


TICK_S = 60  # тревоги владельцу уходят в пределах минуты


async def run(pool, bot) -> None:
    """Сторож бизнес-бота аккаунтов (services/business_bot_watch).

    Каждую минуту — тревоги владельцу (бота сняли, отняли право отвечать); раз в
    SWEEP_EVERY_S — повторы подключения; раз в RECONCILE_EVERY_S — сверка
    подключений с Telegram. Первая сверка — через несколько минут после старта,
    чтобы выкладка не начиналась с волны запросов."""
    from services import business_bot_watch as watch

    sweep_every = max(1, SWEEP_EVERY_S // TICK_S)
    reconcile_every = max(1, watch.RECONCILE_EVERY_S // TICK_S)
    tick = 0
    while True:
        for name, due, step in (
                ("тревоги", True, lambda: watch.drain_alerts(pool, bot)),
                ("повторы", tick % sweep_every == 0, lambda: sweep_once(pool, bot)),
                ("сверка", tick % reconcile_every == 5, lambda: watch.reconcile_once(pool, bot))):
            if not due:
                continue
            try:
                n = await step()
                if n:
                    log.info("business_bot: %s — %s аккаунтов", name, n)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("business_bot: %s не прошли", name, exc_info=True)
        tick += 1
        await asyncio.sleep(TICK_S)
