"""Пассивный слушатель Update-потока флота tg_accounts (push, не poll).

Первопричина: MTProto — не request/response, сервер САМ пушит Updates в
подключённую сессию (так в любом официальном клиенте доставляются сообщения,
статусы «в сети», изменения профиля). Весь остальной код в проекте узнаёт о
происходящем через periodic connect→запрос→disconnect (см. activity_engine.py,
account_warmer.py и др.) — poll, а не push. Business Vault (intent_sensor) уже
событийный, но только для аккаунтов, подключённых через Telegram Business API
(bot/handlers/business_vault.py, @router.business_message()) — обычный флот
tg_accounts под управлением Telethon такой возможности не имел.

Слушать входящие сообщения в чатах, где аккаунт УЖЕ состоит — не эксплойт, а
нормальное поведение клиента: сервер и так обязан доставить это сообщение
подключённой сессии. Прямая польза: меньше активных запросов → меньше
флуд-сигналов → меньше риска бана, плюс мгновенная (а не отложенная до
следующего poll-цикла) реакция intent_sensor на входящие.

── Opt-in, не для всего флота ──────────────────────────────────────────────
Слушатель держит TCP-соединение аккаунта открытым ЧАСАМИ. Единственная сессия
Telegram не терпит двух одновременных подключений (AUTH_KEY_DUPLICATED,
безвозвратная смерть ключа — см. op_worker.py, account_warmer.py). Поэтому:
  • слушаем только аккаунты с явным tg_accounts.listener_enabled=TRUE —
    оператор осознанно выделяет их под мониторинг, а не под обычные операции;
  • захват — через ЕДИНЫЙ арбитр op_worker (claim_listener_share поверх
    try_claim_account/release_accounts). В режиме совместной работы
    (services/shared_sessions) слушатель держит аккаунт ДОЛЕЙ, как операция:
    операции владельца работают с аккаунтом через то же общее подключение,
    а слушатель присоединяется к аккаунту, занятому операциями. Без режима
    захват исключительный, как раньше;
  • продление аренды — БЕСПЛАТНО: op_worker.renew_leases() уже вызывается в
    главном цикле воркера каждый опрос и продлевает ВСЕ аккаунты, арендованные
    этим процессом (см. op_worker.py:1422) — отдельный heartbeat не нужен.

In-memory состояние (`_listening`) не переживает рестарт и не шарится между
воркерами — при перезапуске процесса подключения переустанавливаются со
следующего тика, а зависшие in_operation-флаги освобождает
op_worker.reset_stale_in_operation() при старте (lease истекает сам).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

log = logging.getLogger(__name__)

_SCAN_INTERVAL = 60  # секунд между проверками listener_enabled

# acc_id -> Telethon TelegramClient. Process-local (см. докстринг модуля).
_listening: dict[int, Any] = {}
# acc_id -> операции проверки, которые поставили приём на паузу. Пауза живёт,
# пока операция идёт в этом процессе (см. pause_for_check, _pause_live).
_paused: dict[int, set[int]] = {}
_PAUSE_REASON = "идёт проверка аккаунта"
# Последнее записанное состояние приёма по аккаунту. Пишем в БД и в журнал
# только при смене: проход раз в минуту иначе засыпал бы и то, и другое.
_last_state: dict[int, tuple[str, str]] = {}


def _peer_from_sender(sender: Any) -> dict[str, Any]:
    """Тот же формат dict, что services.vault_service.peer_of() строит из
    aiogram Message — intent_sensor.scan_incoming() ждёт именно его, откуда бы
    сообщение ни пришло (Business API или обычный Telethon-аккаунт)."""
    name = " ".join(
        x for x in (getattr(sender, "first_name", None), getattr(sender, "last_name", None)) if x
    ) or None
    return {
        "peer_user_id": getattr(sender, "id", None),
        "peer_name": name,
        "peer_username": getattr(sender, "username", None),
    }


async def _owns_private_inbox_listener(pool, owner_id: int, acc_id: int) -> bool:
    return bool(await pool.fetchval(
        """SELECT 1 FROM tg_accounts
           WHERE id=$1 AND owner_id=$2 AND is_active IS TRUE
             AND listener_enabled IS TRUE AND COALESCE(acc_status, 'active')='active'
             AND session_str IS NOT NULL
             AND btrim(session_str, CHR(9)||CHR(10)||CHR(13)||' ') <> ''""",
        acc_id, owner_id,
    ))


async def _on_incoming_message(pool, bot, owner_id: int, event,
                               acc_id: int | None = None) -> None:
    """Обработчик events.NewMessage(incoming=True) на слушающем клиенте.

    Личное сообщение ещё и сохраняется в единый инбокс (inbox_messages):
    раньше текст уходил только сенсору намерений, и ответ человека на
    рассылку было не прочитать нигде, кроме самого аккаунта в Telegram."""
    from services.logger import log_exc_swallow

    try:
        if type(acc_id) is not int:
            return
        if not getattr(event, "is_private", False):
            # Группы: только менеджер продаж в выбранных чатах (services/
            # account_sales сам проверит, выбран ли чат и обратились ли к
            # аккаунту). Инбокс и сенсор намерений — по-прежнему только ЛС.
            from services import account_sales

            await account_sales.on_incoming(pool, bot, owner_id, acc_id, event)
            return
        text = getattr(event.message, "message", None)
        if not text:
            return
        try:
            sender = await event.get_sender()
        except Exception:
            sender = None
        peer = _peer_from_sender(sender) if sender else {
            "peer_user_id": getattr(event, "sender_id", None),
            "peer_name": None, "peer_username": None,
        }
        try:
            from services import unified_inbox

            admitted = await unified_inbox.record_incoming_with_alert(
                pool, owner_id, acc_id, peer,
                getattr(event.message, "id", None), text,
                getattr(event.message, "date", None))
        except Exception:
            log_exc_swallow(log, f"audience_listener: запись в инбокс owner={owner_id} упала")
            return
        # False also covers a replay; only a positively committed, private
        # owner-scoped Inbox event may reach the CRM side-effect pipeline.
        if admitted is not True or not await _owns_private_inbox_listener(pool, owner_id, acc_id):
            return
        # Менеджер продаж, назначенный этому аккаунту, отвечает клиенту
        # (services/account_sales). Ответ — отдельной задачей, сбой — в лог.
        try:
            from services import account_sales

            await account_sales.on_incoming(pool, bot, owner_id, acc_id, event)
        except Exception:
            log_exc_swallow(log, f"audience_listener: менеджер продаж owner={owner_id}")
        try:
            from services import lead_desk

            await lead_desk.on_manager_inbound(pool, bot, owner_id, acc_id, peer, text)
        except Exception:
            log_exc_swallow(log, f"audience_listener: ответ менеджеру owner={owner_id}")

        # CRM Manager may await other DB work. Do not start an intent scan on
        # a listener that has lost its current account authority in that gap.
        if not await _owns_private_inbox_listener(pool, owner_id, acc_id):
            return
        from services import intent_sensor

        await intent_sensor.scan_incoming(pool, bot, owner_id, peer, text)
    except Exception:
        log_exc_swallow(log, f"audience_listener: обработка входящего owner={owner_id} упала")


async def _on_outgoing_message(pool, owner_id: int, event, acc_id: int) -> None:
    """Сообщение ушло с аккаунта. Владелец ответил клиенту сам — менеджер
    продаж замолкает в этом чате (services/account_sales.on_outgoing)."""
    from services.logger import log_exc_swallow

    try:
        from services import account_sales

        await account_sales.on_outgoing(pool, owner_id, acc_id, event)
    except Exception:
        log_exc_swallow(log, f"audience_listener: исходящее owner={owner_id}")


async def _note_state(pool, acc_id: int, state: str, reason: str = "") -> None:
    """След приёма в tg_accounts (schema_v502): мини-апп живёт в другом
    процессе и `_listening` не видит. state — connected | waiting | failed,
    пустая строка — слушатель аккаунт больше не берёт."""
    from services.logger import log_exc_swallow

    key = (state, reason)
    if _last_state.get(acc_id) == key:
        return
    _last_state[acc_id] = key
    if state not in ("connected", ""):
        log.info("audience_listener: acc=%d не слушает (%s): %s", acc_id, state, reason)
    try:
        await pool.execute(
            "UPDATE tg_accounts SET listener_state=NULLIF($2, ''), listener_reason=NULLIF($3, ''), "
            "listener_state_at=now(), listener_connected_at=CASE WHEN $2='connected' "
            "THEN now() ELSE listener_connected_at END WHERE id=$1",
            acc_id, state, reason[:200])
    except Exception:
        _last_state.pop(acc_id, None)
        log_exc_swallow(log, f"audience_listener: след приёма acc={acc_id} не записан")


def _failure_reason(exc: BaseException) -> str:
    """Причина неудачного подключения без текста исключения: в нём бывают
    адрес прокси и другие подробности, которым не место на экране."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "Telegram не ответил за 15 секунд"
    text = str(exc)
    if text in ("нет сессии", "сессия не авторизована"):
        return text
    return f"ошибка подключения ({type(exc).__name__})"


async def _holder_reason(pool, acc_id: int) -> str:
    """Почему арбитр не отдал аккаунт слушателю, словами для владельца."""
    from services import op_worker as _opw

    held = await _opw.account_holder(acc_id)
    if held["ops"]:
        names: dict[int, str] = {}
        try:
            rows = await pool.fetch(
                "SELECT id, COALESCE(NULLIF(label, ''), op_type) AS name "
                "FROM operation_queue WHERE id = ANY($1::bigint[])", held["ops"])
            names = {int(r["id"]): str(r["name"] or "") for r in rows or ()}
        except Exception:
            names = {}
        return "занят операцией " + ", ".join(
            f"#{i}" + (f" «{names[i]}»" if names.get(i) else "") for i in held["ops"])
    if held["background"]:
        return "занят фоновой работой (прогрев или проверка)"
    if held["other_process"]:
        return "занят другим процессом"
    return "занят, держатель уже отпустил аккаунт"


async def _start_one(pool, bot, acc_id: int) -> bool:
    """Захватить аккаунт и открыть слушающее соединение. True — подключено."""
    from services.logger import log_exc_swallow
    from services import op_worker as _opw

    if not await _opw.claim_listener_share(acc_id):
        try:
            reason = await _holder_reason(pool, acc_id)
        except Exception:
            reason = "занят другой работой"
        await _note_state(pool, acc_id, "waiting", reason)
        return False

    claimed = True
    try:
        from database import db
        from services.account_manager import _make_client

        acc = await db.get_account_for_telethon(pool, acc_id)
        if not acc or not acc.get("session_str"):
            raise RuntimeError("нет сессии")

        client = _make_client(acc["session_str"], acc)
        # Всё после connect() и до записи в _listening обязано быть под защитой:
        # до этой записи на клиента нет ни одной ссылки, и _stop_one его потом
        # не найдёт. Неавторизованная сессия — не редкость, а основная причина
        # попасть сюда, и каждый такой промах оставлял бы ЖИВОЙ коннект к
        # Telegram на аккаунте, который слушателю не достался.
        #
        # Цена — не память: этот коннект держит процессный мьютекс сессии, то
        # есть блокирует аккаунт для остальных подсистем, а второй коннект на
        # той же сессии — это AUTH_KEY_DUPLICATED и отозванный ключ.
        try:
            await asyncio.wait_for(client.connect(), timeout=15)
            if not await client.is_user_authorized():
                raise RuntimeError("сессия не авторизована")

            from telethon import events

            owner_id = int(acc["owner_id"])
            client.add_event_handler(
                lambda e, _p=pool, _b=bot, _o=owner_id, _a=acc_id: _on_incoming_message(
                    _p, _b, _o, e, _a),
                events.NewMessage(incoming=True),
            )
            client.add_event_handler(
                lambda e, _p=pool, _o=owner_id, _a=acc_id: _on_outgoing_message(
                    _p, _o, e, _a),
                events.NewMessage(outgoing=True),
            )
        except BaseException:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception:
                log_exc_swallow(
                    log, f"audience_listener: disconnect acc={acc_id} после сбоя")
            raise

        if _pause_live(acc_id):
            # Проверка здоровья поставила паузу, пока шло подключение: отдаём
            # аккаунт ей, иначе она ждала бы его зря до конца своего окна.
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception:
                log_exc_swallow(log, f"audience_listener: disconnect acc={acc_id} на паузе")
            claimed = False
            await _opw.release_listener_share(acc_id)
            await _note_state(pool, acc_id, "waiting", _PAUSE_REASON)
            return False
        _listening[acc_id] = client
        log.info("audience_listener: acc=%d подключён (owner=%d)", acc_id, owner_id)
        await _note_state(pool, acc_id, "connected")
        return True
    except Exception as e:
        log_exc_swallow(log, f"audience_listener: не удалось подключить acc={acc_id}: {e}")
        await _note_state(pool, acc_id, "failed", _failure_reason(e))
        if claimed:
            try:
                await _opw.release_listener_share(acc_id)
            except Exception:
                pass
        return False


async def _stop_one(acc_id: int) -> None:
    """Отключить и освободить аккаунт обратно арбитру."""
    from services.logger import log_exc_swallow

    client = _listening.pop(acc_id, None)
    if client is not None:
        try:
            await asyncio.wait_for(client.disconnect(), timeout=5)
        except Exception:
            log_exc_swallow(log, f"audience_listener: disconnect acc={acc_id} упал")
    try:
        from services import op_worker as _opw

        await _opw.release_listener_share(acc_id)
    except Exception:
        log_exc_swallow(log, f"audience_listener: release acc={acc_id} упал")
    log.info("audience_listener: acc=%d отключён", acc_id)


def _pause_live(acc_id: int) -> bool:
    """Стоит ли пауза: хотя бы одна поставившая её операция ещё идёт.

    Снимать паузу отдельным вызовом не нужно: операция, которая кончилась,
    упала или прервана, уходит из op_worker._active_op_ids, и пауза гаснет сама."""
    ops = _paused.get(int(acc_id))
    if not ops:
        return False
    from services import op_worker as _opw

    ops.intersection_update(_opw._active_op_ids)
    if not ops:
        _paused.pop(int(acc_id), None)
        return False
    return True


async def pause_for_check(pool, op_id: int, acc_ids) -> list[int]:
    """Отпустить аккаунты на время проверки здоровья. Вернёт поставленных на паузу.

    Слушатель держит сессию часами, а второе подключение той же сессии — это
    AUTH_KEY_DUPLICATED. Поэтому проверка, которую владелец запустил сам, без
    паузы не получала такие аккаунты вовсе. Пауза отключает клиента и отдаёт
    аренду арбитру; пока операция идёт, проход `tick` аккаунт не подключает.
    """
    paused: list[int] = []
    for raw in dict.fromkeys(acc_ids):
        acc_id = int(raw)
        _paused.setdefault(acc_id, set()).add(int(op_id))
        paused.append(acc_id)
        if acc_id in _listening:
            await _stop_one(acc_id)
            await _note_state(pool, acc_id, "waiting", _PAUSE_REASON)
    return paused


def client_for(acc_id: int) -> Any | None:
    """Живой клиент аккаунта, который слушает ЭТОТ процесс, иначе None.

    Аккаунт под слушателем арендован у арбитра: операция его не получит, а
    второе подключение той же сессии — AUTH_KEY_DUPLICATED. Поэтому разовое
    действие от его имени (ответ менеджера, профиль человека) идёт через
    этот же клиент.
    """
    client = _listening.get(int(acc_id))
    if client is None:
        return None
    try:
        return client if client.is_connected() else None
    except Exception:
        return None


async def desired_accounts(pool) -> set[int]:
    """Кто СЕЙЧАС должен слушаться: listener_enabled, живая сессия, не забанен.

    Чистая от побочных эффектов выборка — тестируется отдельно от подключения."""
    rows = await pool.fetch(
        """SELECT id FROM tg_accounts
           WHERE listener_enabled = TRUE AND is_active = TRUE
             AND session_str IS NOT NULL AND session_str <> ''
             AND COALESCE(acc_status, 'active') = 'active'"""
    )
    return {int(r["id"]) for r in (rows or [])}


async def _drop_disconnected() -> None:
    """Убрать из _listening тех, кто уже не подключён.

    Единственный признак «слушаем» был — запись в `_listening`, а она переживает
    обрыв соединения. Клиент создаётся с `connection_retries=1`, то есть после
    неудачной попытки Telethon сдаётся и остаётся отключённым НАВСЕГДА. Дальше
    получалось худшее из двух: обновления не приходят (слушатель глухой, и
    оператор об этом не узнает), а аккаунт при этом так и числится арендованным
    у арбитра — то есть выведен и из обычных операций тоже.

    Здесь только снимаем запись и отпускаем аренду; подключит заново тот же
    проход `tick`, обычным путём.
    """
    for acc_id, client in list(_listening.items()):
        try:
            alive = bool(client.is_connected())
        except Exception:
            # Не смогли спросить — считаем мёртвым: переподключение безопаснее
            # глухого слушателя, держащего аккаунт.
            alive = False
        if not alive:
            log.warning(
                "audience_listener: acc=%d потерял соединение — переподключаем",
                acc_id)
            await _stop_one(acc_id)


async def tick(pool, bot) -> None:
    """Один проход: снять оборвавшихся, остановить лишних, подключить недостающих."""
    from services.logger import log_exc_swallow

    try:
        wanted = await desired_accounts(pool)
    except Exception:
        log_exc_swallow(log, "audience_listener: выборка listener_enabled упала")
        return

    await _drop_disconnected()

    for acc_id in [a for a in _listening if a not in wanted]:
        await _stop_one(acc_id)
        await _note_state(pool, acc_id, "")

    for acc_id in wanted:
        if acc_id not in _listening and not _pause_live(acc_id):
            await _start_one(pool, bot, acc_id)


async def run(pool, bot) -> None:
    """Фоновый цикл — регистрируется из main.py рядом с ghost_engine/immunity_engine."""
    from services.logger import log_exc_swallow

    log.info("audience_listener: старт (интервал=%ds)", _SCAN_INTERVAL)
    while True:
        try:
            await tick(pool, bot)
        except Exception:
            log_exc_swallow(log, "audience_listener: цикл упал (продолжаем)")
        await asyncio.sleep(_SCAN_INTERVAL)
