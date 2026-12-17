"""Движок репортинга — массовые жалобы на пользователей, каналы, сообщения.

Использует ReportPeerRequest (на профиль/канал) и ReportRequest (на сообщения).
Каждый аккаунт отправляет одну жалобу с небольшой паузой.

Надёжность (жалоба владельца «операция периодически падает»): отправка жалобы —
это цепочка connect → разрешить цель → вызвать report, и падение ЛЮБОГО звена
раньше считалось провалом аккаунта. Большинство таких падений транзиентны:
кратковременный сетевой сбой на подключении, промах кэша при разрешении
@username (его чинит полное разрешение), короткий FloodWait. Поэтому здесь:
  * подключение — с одним повтором на транзиентном сбое;
  * разрешение цели — через get_input_entity (часто из кэша, без запроса), а на
    промахе — полное get_entity (резолвит не виденные раньше @username/ссылки/ID);
  * короткий FloodWait пережидаем на месте и повторяем ОДИН раз; длинный —
    отдаём наверх (flood_wait), чтобы исполнитель поставил cooldown, а не держал
    арендованный аккаунт подключённым без единого запроса.
Остаётся честным: если звено упало окончательно, аккаунт отдаёт ok=False с
причиной — исход операции по-прежнему считается по факту (см. op_worker).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from telethon.errors import FloodWaitError

from services.logger import log_exc_swallow

log = logging.getLogger(__name__)

_CONNECT_TIMEOUT = 15.0
_ACTION_TIMEOUT = 12.0

# Короткий FloodWait дешевле переждать на месте и повторить; длинный держать
# нельзя — арендованный аккаунт висел бы подключённым без запросов, ровно то
# поведение, от которого Telegram отзывает сессию. Порог намеренно маленький:
# межцелевые паузы операции и так секундные.
_MAX_FLOOD_INLINE = 25

REPORT_REASONS = {
    "spam":       ("🗑 Спам", "InputReportReasonSpam"),
    "violence":   ("⚔️ Насилие", "InputReportReasonViolence"),
    "porn":       ("🔞 Порнография", "InputReportReasonPornography"),
    "childabuse": ("🚨 Насилие над детьми", "InputReportReasonChildAbuse"),
    "drugs":      ("💊 Наркотики", "InputReportReasonIllegalDrugs"),
    "fake":       ("🎭 Фейк", "InputReportReasonFake"),
    "personal":   ("🔓 Личные данные", "InputReportReasonPersonalDetails"),
    "other":      ("📋 Другое", "InputReportReasonOther"),
}


def _get_reason(reason_key: str):
    from telethon.tl.types import (
        InputReportReasonChildAbuse,
        InputReportReasonFake,
        InputReportReasonIllegalDrugs,
        InputReportReasonOther,
        InputReportReasonPersonalDetails,
        InputReportReasonPornography,
        InputReportReasonSpam,
        InputReportReasonViolence,
    )
    mapping = {
        "spam":       InputReportReasonSpam(),
        "violence":   InputReportReasonViolence(),
        "porn":       InputReportReasonPornography(),
        "pornography": InputReportReasonPornography(),
        "childabuse": InputReportReasonChildAbuse(),
        # Алиасы UI/легаси-ключей: иначе «Нарушения с детьми» уходила как Other.
        "child_abuse": InputReportReasonChildAbuse(),
        "csam":       InputReportReasonChildAbuse(),
        "drugs":      InputReportReasonIllegalDrugs(),
        "fake":       InputReportReasonFake(),
        "fake_account": InputReportReasonFake(),
        "personal":   InputReportReasonPersonalDetails(),
        "other":      InputReportReasonOther(),
    }
    # НЕЗНАКОМЫЙ ключ → Other, а НЕ Spam: подмена на более «удобную»/частую
    # причину — именно то, что запрещено (повод обязан совпадать с нарушением).
    return mapping.get(reason_key, InputReportReasonOther())


def _is_transient(exc: BaseException) -> bool:
    """Сбой, который имеет смысл повторить (сеть/таймаут), а не отказ по сути."""
    return isinstance(exc, (asyncio.TimeoutError, ConnectionError, OSError))


async def _connect(client) -> None:
    """Подключить клиент с одним повтором на транзиентном сбое.

    Первый коннект часто обрывается на холодном прокси/релее; слепой провал на
    нём помечал аккаунт неудачником, хотя второй заход проходит.
    """
    last: BaseException | None = None
    for attempt in (1, 2):
        try:
            await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
            return
        except FloodWaitError:
            raise
        except Exception as exc:
            last = exc
            if attempt == 2 or not _is_transient(exc):
                raise
            await asyncio.sleep(1.5)
    if last is not None:
        raise last


# Общее ядро разрешения цели — ОДНО место на весь продукт (massовая жалоба и
# Strike). Класс ошибки берём оттуда же и ре-экспортируем под прежним именем,
# чтобы внешние импорты reporter_engine.ReportTargetUnresolvable не сломались.
from services.report_target import (  # noqa: E402
    ReportTargetUnresolvable,
    resolve_report_target,
    submit_message_report,
)


async def _resolve_peer(client, target_ref):
    """Устойчиво разрешить цель жалобы в сущность/InputPeer — через общее ядро.

    Разбор @username / t.me-ссылок / приватных инвайтов (t.me/+HASH,
    joinchat/HASH) живёт в services.report_target и общий со Strike: по голой
    ссылке get_entity приватную группу НЕ находит, и массовая жалоба падала с
    «Cannot find any entity». FloodWait пробрасываем — его переждёт верх.
    """
    entity, _joined = await resolve_report_target(
        client, target_ref, timeout=_ACTION_TIMEOUT)
    return entity


async def _report_call(client, request):
    """Вызвать report-запрос, пережидая КОРОТКИЙ FloodWait один раз.

    Длинный FloodWait пробрасываем наверх — его нельзя пережидать на живом
    арендованном коннекте.
    """
    for attempt in (1, 2):
        try:
            return await asyncio.wait_for(client(request), timeout=_ACTION_TIMEOUT)
        except FloodWaitError as fw:
            secs = int(getattr(fw, "seconds", 0) or 0)
            if attempt == 1 and 0 < secs <= _MAX_FLOOD_INLINE:
                await asyncio.sleep(secs + 1)
                continue
            raise


async def report_peer(
    session_string: str,
    _acc: dict | None,
    target_ref: str,
    reason_key: str,
    message_text: str = "",
) -> dict[str, Any]:
    """Пожаловаться на пользователя или канал (ReportPeerRequest)."""
    from telethon.tl.functions.account import ReportPeerRequest

    from services.account_manager import _make_client

    client = _make_client(session_string, _acc)
    try:
        await _connect(client)
        peer = await _resolve_peer(client, target_ref)
        reason = _get_reason(reason_key)
        await _report_call(
            client, ReportPeerRequest(peer=peer, reason=reason, message=message_text[:512]))
        return {"ok": True, "error": None}
    except FloodWaitError as fw:
        secs = int(getattr(fw, "seconds", 0) or 0)
        log.debug("report_peer target=%s flood_wait=%ss", target_ref, secs)
        return {"ok": False, "error": f"Telegram попросил подождать {secs}с",
                "flood_wait": secs, "retryable": True}
    except ReportTargetUnresolvable as exc:
        # Понятная причина (приватная ссылка/просрочена/закрыта) — отдаём
        # владельцу её, а не сырой «Cannot find any entity …».
        log.debug("report_peer target=%s unresolvable: %s", target_ref, exc.user_message)
        return {"ok": False, "error": exc.user_message, "retryable": exc.retryable}
    except Exception as exc:
        err = str(exc)[:150]
        log.debug("report_peer target=%s error: %s", target_ref, err)
        return {"ok": False, "error": err, "retryable": _is_transient(exc)}
    finally:
        try:
            await client.disconnect()
        except Exception:
            log_exc_swallow(log, "report_peer: disconnect")


async def report_message(
    session_string: str,
    _acc: dict | None,
    channel_ref: str,
    msg_ids: list[int],
    reason_key: str,
    message_text: str = "",
) -> dict[str, Any]:
    """Пожаловаться на конкретные сообщения в канале/группе.

    Telegram сменил `messages.report`: причина больше не передаётся объектом
    (`reason:ReportReason`), метод принимает `option:bytes` и отвечает
    `ReportResult` — список поводов присылает сам сервер, из него надо выбрать.
    Старый вызов с `reason=…` на текущем слое падал TypeError ещё до отправки,
    то есть жалоба на сообщения не уходила вообще. Выбор повода — строго по
    реальному нарушению (`reason_key`), без подмены на более тяжёлую причину;
    общий опционный поток живёт в services.report_target.
    """
    from telethon.tl.functions.messages import ReportRequest

    from services.account_manager import _make_client

    client = _make_client(session_string, _acc)
    try:
        await _connect(client)
        peer = await _resolve_peer(client, channel_ref)
        ok = await submit_message_report(
            client, ReportRequest, peer, msg_ids, reason_key,
            message_text[:512], timeout=_ACTION_TIMEOUT)
        if not ok:
            return {"ok": False,
                    "error": "Telegram не предложил повод, совпадающий с "
                             "нарушением — жалоба не отправлена",
                    "retryable": False}
        return {"ok": True, "error": None}
    except FloodWaitError as fw:
        secs = int(getattr(fw, "seconds", 0) or 0)
        log.debug("report_message channel=%s flood_wait=%ss", channel_ref, secs)
        return {"ok": False, "error": f"Telegram попросил подождать {secs}с",
                "flood_wait": secs, "retryable": True}
    except ReportTargetUnresolvable as exc:
        log.debug("report_message channel=%s unresolvable: %s", channel_ref,
                  exc.user_message)
        return {"ok": False, "error": exc.user_message, "retryable": exc.retryable}
    except Exception as exc:
        err = str(exc)[:150]
        log.debug("report_message channel=%s error: %s", channel_ref, err)
        return {"ok": False, "error": err, "retryable": _is_transient(exc)}
    finally:
        try:
            await client.disconnect()
        except Exception:
            log_exc_swallow(log, "report_message: disconnect")


def parse_target_ref(text: str) -> str:
    """Нормализует ссылку/username цели → @username, числовой ID, или
    канонический https://t.me/+HASH для приватных invite-ссылок.

    Delegates to account_manager.normalize_telegram_join_ref — the previous
    regex here matched "t.me/joinchat/HASH" as if "joinchat" were a public
    username, and didn't match "t.me/+HASH" at all, silently corrupting
    private invite links.
    """
    text = text.strip()
    if re.match(r"^-?\d+$", text):
        return text  # numeric chat ID — not a join ref, pass through as-is

    from services.account_manager import format_telegram_join_ref_display

    formatted = format_telegram_join_ref_display(text)
    return formatted or text


# ══════════════════════════════════════════════════════════════════════════════
# Полный поток жалобы аккаунтом флота: ОТКРЫТЬ → ПОЖАЛОВАТЬСЯ → ЗАБЛОКИРОВАТЬ/ПОКИНУТЬ
# ══════════════════════════════════════════════════════════════════════════════
#
# Жалоба владельца: выбранный аккаунт флота не вступал в канал/чат и не
# открывал бота, не выбирал из ресурса сообщения для жалобы и не жаловался
# перед уходом. report_peer/report_message выше делают ровно один запрос
# report и отключаются — это не то, что делает человек в клиенте Telegram.
# Здесь — тот же путь, что у человека:
#   1. открыть ресурс: канал/супергруппа — вступить (JoinChannel), бот — нажать
#      «Старт» (/start), если диалога ещё нет; личный профиль/группа по
#      инвайту — открыть диалог (инвайт уже вступил при разрешении цели);
#   2. выбрать сообщения: последние сообщения САМОГО ресурса (не свои, не
#      служебные) — если владелец не указал ID явно;
#   3. «Пожаловаться»: messages.report на выбранные сообщения (опционный поток,
#      повод строго по нарушению) + account.reportPeer на сам ресурс;
#   4. уйти: бот/пользователь — заблокировать; канал/чат — покинуть. Уходим и
#      при неудачной жалобе, чтобы аккаунт не оставался в запрещённом ресурсе.
#      Исключение — ресурс, где аккаунт создатель/админ: оттуда не уходим.
#
# Тип сущности различаем по имени класса и полям, а не через isinstance: под
# заглушкой telethon из conftest телетоновские типы — не классы.

_DEFAULT_PICK_LIMIT = 10      # сколько сообщений ресурса прикладываем к жалобе
_HISTORY_SCAN = 40            # сколько последних сообщений просматриваем
_BOT_REPLY_WAIT = 4.0         # пауза после /start, чтобы бот успел ответить


def resource_kind(entity: Any) -> str:
    """'channel' | 'group' | 'bot' | 'user' — что за ресурс у жалобы."""
    cls = type(entity).__name__
    if cls in ("User", "InputPeerUser", "UserFull") or hasattr(entity, "bot"):
        return "bot" if getattr(entity, "bot", False) else "user"
    if cls in ("Chat", "ChatForbidden", "InputPeerChat"):
        return "group"
    if getattr(entity, "megagroup", False) or getattr(entity, "gigagroup", False):
        return "group"
    return "channel"


def _is_owner_side(entity: Any) -> bool:
    """Аккаунт — создатель/админ ресурса: уходить нельзя (это ресурс владельца)."""
    return bool(getattr(entity, "creator", False)
                or getattr(entity, "admin_rights", None))


def _is_supergroup_or_channel(entity: Any) -> bool:
    return type(entity).__name__ in ("Channel", "ChannelForbidden",
                                     "InputPeerChannel", "InputChannel") \
        or hasattr(entity, "broadcast") or hasattr(entity, "megagroup")


async def _open_resource(client, entity: Any, kind: str, R: dict) -> Any:
    """Шаг 1: открыть ресурс. Возвращает (возможно обновлённую) сущность."""
    if kind in ("channel", "group") and _is_supergroup_or_channel(entity):
        # left=False → уже участник; у сущности без поля считаем «не участник».
        if getattr(entity, "left", True) is False:
            R["opened"] = True
            return entity
        from telethon.tl.functions.channels import JoinChannelRequest
        try:
            _req = JoinChannelRequest(channel=entity)
            # Интервал вступлений (30 с) выжидаем до таймаута действия (12 с).
            from services.account_manager import pace_turn
            await pace_turn(client, _req)
            resp = await asyncio.wait_for(client(_req), timeout=_ACTION_TIMEOUT)
            R["opened"] = True
            R["joined"] = True
            fresh = getattr(resp, "chats", None) or []
            eid = getattr(entity, "id", None)
            for ch in fresh:
                if getattr(ch, "id", None) == eid:
                    return ch
        except FloodWaitError:
            raise
        except Exception as exc:
            up = str(exc).upper()
            if "USER_ALREADY_PARTICIPANT" in up:
                R["opened"] = True
            else:
                # Публичный канал читаем и без вступления — жалобу всё равно
                # подаём, а причину вступления отдаём в отчёт.
                R["open_error"] = str(exc)[:120]
                log.debug("report_resource: join failed: %s", exc)
        return entity
    if kind == "bot":
        # «Открыть бота» = диалог с ним. Если диалога ещё нет — /start, как
        # человек нажимает «Старт», чтобы бот прислал свои сообщения.
        try:
            has = await asyncio.wait_for(
                client.get_messages(entity, limit=1), timeout=_ACTION_TIMEOUT)
        except FloodWaitError:
            raise
        except Exception:
            has = []
        if not has:
            try:
                await asyncio.wait_for(
                    client.send_message(entity, "/start"), timeout=_ACTION_TIMEOUT)
                R["started_bot"] = True
                await asyncio.sleep(_BOT_REPLY_WAIT)
            except FloodWaitError:
                raise
            except Exception as exc:
                R["open_error"] = str(exc)[:120]
                log.debug("report_resource: /start failed: %s", exc)
        R["opened"] = True
        return entity
    # Пользователь / обычная группа (по инвайту уже вступили при разрешении).
    R["opened"] = True
    return entity


async def _pick_messages(client, entity: Any, limit: int) -> list[int]:
    """Шаг 2: выбрать сообщения самого ресурса для жалобы.

    Берём последние сообщения, отбрасывая служебные (вступления, закрепы…) и
    СВОИ (например, наш /start боту) — жаловаться на них бессмысленно.
    """
    try:
        msgs = await asyncio.wait_for(
            client.get_messages(entity, limit=_HISTORY_SCAN), timeout=20.0)
    except FloodWaitError:
        raise
    except Exception as exc:
        log.debug("report_resource: history failed: %s", exc)
        return []
    ids: list[int] = []
    for m in msgs or []:
        mid = getattr(m, "id", None)
        if not mid or getattr(m, "action", None) or getattr(m, "out", False):
            continue
        ids.append(int(mid))
        if len(ids) >= limit:
            break
    return ids


async def _close_resource(client, entity: Any, kind: str, R: dict) -> None:
    """Шаг 4: уйти — бот/пользователь → заблокировать, канал/чат → покинуть."""
    if kind in ("bot", "user"):
        from telethon.tl.functions.contacts import BlockRequest
        try:
            await asyncio.wait_for(client(BlockRequest(id=entity)),
                                   timeout=_ACTION_TIMEOUT)
            R["blocked"] = True
        except Exception as exc:
            R["close_error"] = str(exc)[:120]
            log.debug("report_resource: block failed: %s", exc)
        return
    if _is_owner_side(entity):
        R["close_skipped"] = "аккаунт — админ ресурса"
        return
    if _is_supergroup_or_channel(entity):
        if not (R.get("joined") or getattr(entity, "left", True) is False):
            return  # не состоим — покидать нечего
        from telethon.tl.functions.channels import LeaveChannelRequest
        try:
            await asyncio.wait_for(client(LeaveChannelRequest(channel=entity)),
                                   timeout=_ACTION_TIMEOUT)
            R["left"] = True
        except Exception as exc:
            R["close_error"] = str(exc)[:120]
            log.debug("report_resource: leave failed: %s", exc)
        return
    # Обычная (не супер-) группа: выйти = удалить себя из чата.
    from telethon.tl.functions.messages import DeleteChatUserRequest
    from telethon.tl.types import InputUserSelf
    try:
        await asyncio.wait_for(
            client(DeleteChatUserRequest(chat_id=getattr(entity, "id", entity),
                                         user_id=InputUserSelf())),
            timeout=_ACTION_TIMEOUT)
        R["left"] = True
    except Exception as exc:
        R["close_error"] = str(exc)[:120]
        log.debug("report_resource: leave chat failed: %s", exc)


async def report_resource(
    session_string: str,
    _acc: dict | None,
    target_ref: str,
    reason_key: str,
    message_text: str = "",
    msg_ids: list[int] | None = None,
    *,
    pick_limit: int = _DEFAULT_PICK_LIMIT,
) -> dict[str, Any]:
    """Жалоба аккаунтом флота так, как её подаёт человек в клиенте Telegram:
    открыть ресурс → выбрать сообщения → «Пожаловаться» → заблокировать/покинуть.

    msg_ids — явно указанные владельцем сообщения; без них аккаунт сам берёт
    последние сообщения ресурса. ok=True, если ушла хотя бы одна жалоба (на
    сообщения или на сам ресурс). Поля отчёта: kind, opened, joined,
    started_bot, msgs_reported, peer_reported, blocked, left.
    """
    from telethon.tl.functions.account import ReportPeerRequest
    from telethon.tl.functions.messages import ReportRequest

    from services.account_manager import _make_client

    R: dict[str, Any] = {
        "ok": False, "error": None, "kind": None, "opened": False,
        "joined": False, "started_bot": False, "msgs_reported": 0,
        "peer_reported": False, "blocked": False, "left": False,
    }
    client = _make_client(session_string, _acc)
    entity = None
    kind = None
    try:
        await _connect(client)
        entity, joined = await resolve_report_target(
            client, target_ref, timeout=_ACTION_TIMEOUT, full_entity=True)
        if joined:
            R["joined"] = True
        kind = resource_kind(entity)
        R["kind"] = kind

        # 1. Открыть ресурс.
        entity = await _open_resource(client, entity, kind, R)

        # 2. Выбрать сообщения.
        ids = [int(i) for i in (msg_ids or []) if int(i) > 0][:50]
        if not ids:
            ids = await _pick_messages(client, entity, max(1, int(pick_limit)))
        R["msg_ids"] = ids

        # 3. Пожаловаться: на сообщения ресурса + на сам ресурс.
        errors: list[str] = []
        if ids:
            try:
                if await submit_message_report(
                        client, ReportRequest, entity, ids, reason_key,
                        message_text[:512], timeout=_ACTION_TIMEOUT):
                    R["msgs_reported"] = len(ids)
                else:
                    errors.append("Telegram не предложил повод, совпадающий с "
                                  "нарушением, — жалоба на сообщения не отправлена")
            except FloodWaitError:
                raise
            except Exception as exc:
                errors.append(f"жалоба на сообщения: {str(exc)[:100]}")
        try:
            await _report_call(client, ReportPeerRequest(
                peer=entity, reason=_get_reason(reason_key),
                message=message_text[:512]))
            R["peer_reported"] = True
        except FloodWaitError:
            if not R["msgs_reported"]:
                raise
            errors.append("жалоба на ресурс: Telegram попросил подождать")
        except Exception as exc:
            errors.append(f"жалоба на ресурс: {str(exc)[:100]}")

        R["ok"] = bool(R["msgs_reported"] or R["peer_reported"])
        if not R["ok"]:
            R["error"] = "; ".join(errors) or "Жалоба не отправлена"
            R["retryable"] = False
        elif errors:
            R["warnings"] = errors
        return R
    except FloodWaitError as fw:
        secs = int(getattr(fw, "seconds", 0) or 0)
        R.update(ok=False, error=f"Telegram попросил подождать {secs}с",
                 flood_wait=secs, retryable=True)
        return R
    except ReportTargetUnresolvable as exc:
        R.update(ok=False, error=exc.user_message, retryable=exc.retryable)
        return R
    except Exception as exc:
        R.update(ok=False, error=str(exc)[:150], retryable=_is_transient(exc))
        return R
    finally:
        # 4. Уйти — после попытки жалобы, в том числе неудачной.
        if entity is not None and kind is not None:
            try:
                await _close_resource(client, entity, kind, R)
            except Exception:
                log_exc_swallow(log, "report_resource: close")
        try:
            await client.disconnect()
        except Exception:
            log_exc_swallow(log, "report_resource: disconnect")
