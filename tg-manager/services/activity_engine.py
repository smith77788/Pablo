"""
Activity Engine — органическая активность в собственных ресурсах.

В отличие от account_warmer (разогрев через публичные каналы),
этот движок работает с СОБСТВЕННЫМИ ресурсами пользователя:
каналы, группы, боты. Создаёт органическую активность:
читает посты, ставит реакции, оставляет комментарии.

Профили активности:
- reader    — чтение, просмотр, ReadHistory (безопасно, низкий риск)
- commenter — комментарии в discussion group (средний риск)
- reactor   — реакции на посты (средний риск)
- mixed     — все типы в пропорции

Адаптивный пейсинг: при FloodWait удваивает паузы до 8× от базового.
Кросс-аккаунтное взаимодействие: несколько аккаунтов → те же ресурсы.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Optional

import asyncpg

from database import db
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)

# Потолок одиночного запроса к Telegram в этом фоновом цикле.
#
# Здесь он не «на всякий случай»: цикл держит аккаунт через единый арбитр
# op_worker.try_claim_account, а отпускает его в finally. Повисший запрос
# (мёртвый прокси отдаёт half-open сокет: TCP есть, ответа нет и не будет) из
# finally не возвращается НИКОГДА, поэтому аккаунт остаётся в
# op_worker._accounts_in_use, а renew_leases() продлевает его аренду каждые
# 30 секунд — вечно. Реконсилер такую строку не чистит намеренно: для него
# живая память держателя и есть доказательство занятости. Итог — аккаунт
# навсегда «занят операцией»: он выпадает и из операций владельца, и из
# прогрева, и из призрака, и заметить это можно только по счётчику флота.
#
# 45 секунд — щедро: живой Telegram отвечает за секунды. Занижать нельзя,
# ложный таймаут уводит действие в повтор, то есть в лишний запрос по Telegram.
_TG_TIMEOUT = 45


_REACTIONS = ["👍", "❤️", "🔥", "🎉", "👏", "😍", "💯", "🤩", "😂", "🏆"]
_COMMENT_TEXTS = [
    "👍",
    "Спасибо!",
    "Интересно",
    "Согласен",
    "Хорошая тема",
    "Полезная информация",
    "Да, именно",
    "Отличный материал!",
    "Актуально",
    "👏",
    "Интересная точка зрения",
    "Благодарю за пост",
    "Продолжайте",
    "Поддерживаю",
    "Спасибо за контент",
    "Очень полезно",
    "🔥",
    "Хороший контент",
    "Важная тема",
]

_FATAL_ERRORS = frozenset(
    {
        "UserDeactivatedBanError",
        "AuthKeyUnregisteredError",
        "PhoneNumberBannedError",
        "SessionRevokedError",
    }
)

# Веса действий по профилям (action, weight)
_PROFILE_ACTIONS: dict[str, list[tuple[str, int]]] = {
    "reader": [
        ("read_resource", 50),
        ("mark_read", 30),
        ("view_profile", 20),
    ],
    "commenter": [
        ("read_resource", 25),
        ("send_comment", 45),
        ("forward_to_saved", 30),
    ],
    "reactor": [
        ("read_resource", 30),
        ("send_reaction", 50),
        ("vote_poll", 20),
    ],
    "mixed": [
        ("read_resource", 25),
        ("send_reaction", 25),
        ("send_comment", 20),
        ("mark_read", 15),
        ("forward_to_saved", 10),
        ("vote_poll", 5),
    ],
}

# Подписи профиля — ОДИН список на бота и мини-апп. Здесь лежала английская
# копия («Reader», «Commenter»), которую не звал никто, а бот держал рядом
# свою русскую (`_RACT_PROFILE_LABELS`). Владелец английского не читает, и
# две копии одного списка значат, что на новом профиле два интерфейса скажут
# разное — поэтому список публичный и один.
PROFILE_LABELS = {
    "reader": "📖 Читатель — чтение и просмотр (низкий риск)",
    "commenter": "💬 Комментатор — акцент на комментарии",
    "reactor": "❤️ Реагирующий — акцент на реакции",
    "mixed": "🔀 Смешанный — все типы действий",
}

# Статусы сессии (schema_v70): active | paused | completed | cancelled.
STATUS_LABELS = {
    "active": "🟢 Работает",
    "paused": "⏸ Пауза",
    "completed": "✅ Завершена",
    "cancelled": "🚫 Отменена",
}

ACTION_LABELS = {
    "read_resource": "📖 Читал ресурс",
    "mark_read": "✅ Отметил прочитанным",
    "view_profile": "👁 Просматривал инфо",
    "send_reaction": "❤️ Поставил реакцию",
    "send_comment": "💬 Оставил комментарий",
    "forward_to_saved": "📌 Сохранил пост",
    "vote_poll": "📊 Проголосовал",
}


def _pick_action(profile: str) -> str:
    """Выбирает действие по весам профиля."""
    options = _PROFILE_ACTIONS.get(profile, _PROFILE_ACTIONS["mixed"])
    total = sum(w for _, w in options)
    r = random.randint(1, total)
    cumulative = 0
    for action, weight in options:
        cumulative += weight
        if r <= cumulative:
            return action
    return options[0][0]


async def get_own_resources(
    pool: asyncpg.Pool, owner_id: int, refs: Optional[list[str]] = None
) -> list[dict]:
    """Загружает собственные ресурсы пользователя как цели активности."""
    resources: list[dict] = []
    try:
        if refs:
            for ref in refs:
                resources.append({"ref": ref, "type": "channel"})
            return resources

        channels = await pool.fetch(
            """SELECT DISTINCT
                  COALESCE('@'||username, channel_id::text) AS ref,
                  COALESCE(title, username, 'id'||channel_id::text) AS label,
                  'channel' AS rtype
               FROM managed_channels
               WHERE owner_id=$1
               LIMIT 15""",
            owner_id,
        )
        bots = await pool.fetch(
            """SELECT DISTINCT '@'||username AS ref,
                  COALESCE(first_name, username) AS label,
                  'bot' AS rtype
               FROM managed_bots
               WHERE added_by=$1 AND is_active=TRUE
                 AND username IS NOT NULL AND username != ''
               LIMIT 5""",
            owner_id,
        )
        for r in channels:
            resources.append({"ref": r["ref"], "type": r["rtype"], "label": r["label"]})
        for r in bots:
            resources.append({"ref": r["ref"], "type": r["rtype"], "label": r["label"]})
    except Exception as e:
        log.debug("activity_engine.get_own_resources owner=%d: %s", owner_id, e)
    return resources


# Какие действия оживления видны другим людям и рискованны для аккаунта, и как
# они называются в суточном бюджете (account_budget._COUNTED_ACTIONS). Чтение,
# отметка о прочтении, просмотр профиля, пересылка в «Избранное» и голос в
# опросе не считаются: «view» в бюджете — это накрутка просмотров, а не чтение.
_BUDGET_ACTION = {"send_reaction": "reaction", "send_comment": "post"}


async def _act_read(client, ref: str) -> bool:
    try:
        entity = await asyncio.wait_for(client.get_entity(ref), timeout=_TG_TIMEOUT)
        limit = random.randint(5, 12)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=limit), timeout=_TG_TIMEOUT)
        for _ in msgs:
            await asyncio.sleep(random.uniform(1.0, 3.0))
        await asyncio.sleep(random.uniform(2, 6))
        return True
    except Exception as e:
        if type(e).__name__ in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "activity read %s", ref)
        return False


async def _act_mark_read(client, ref: str) -> bool:
    try:
        from telethon.tl.functions.messages import ReadHistoryRequest

        entity = await asyncio.wait_for(client.get_entity(ref), timeout=_TG_TIMEOUT)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=5), timeout=_TG_TIMEOUT)
        if msgs:
            await asyncio.wait_for(client(ReadHistoryRequest(peer=entity, max_id=msgs[0].id)), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(1, 3))
        return True
    except Exception as e:
        if type(e).__name__ in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "activity mark_read %s", ref)
        return False


async def _act_react(client, ref: str) -> bool:
    try:
        from telethon.tl.functions.messages import SendReactionRequest
        from telethon.tl.types import ReactionEmoji

        entity = await asyncio.wait_for(client.get_entity(ref), timeout=_TG_TIMEOUT)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=10), timeout=_TG_TIMEOUT)
        if not msgs:
            return False
        msg = random.choice(list(msgs))
        emoticon = random.choice(_REACTIONS)
        await asyncio.wait_for(client(
            SendReactionRequest(
                peer=entity,
                msg_id=msg.id,
                reaction=[ReactionEmoji(emoticon=emoticon)],
            )
        ), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(1, 4))
        return True
    except Exception as e:
        if type(e).__name__ in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "activity react %s", ref)
        return False


async def _act_comment(client, ref: str) -> bool:
    try:
        from telethon.tl.functions.channels import GetFullChannelRequest

        entity = await asyncio.wait_for(client.get_entity(ref), timeout=_TG_TIMEOUT)
        if not getattr(entity, "broadcast", False):
            return False
        full = await asyncio.wait_for(client(GetFullChannelRequest(entity)), timeout=_TG_TIMEOUT)
        linked_id = getattr(full.full_chat, "linked_chat_id", None)
        if not linked_id:
            return False
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=15), timeout=_TG_TIMEOUT)
        candidates = [m for m in msgs if m.replies and m.replies.replies >= 0]
        if not candidates:
            return False
        post = random.choice(candidates[:5])
        comment = random.choice(_COMMENT_TEXTS)
        discussion = await asyncio.wait_for(client.get_entity(linked_id), timeout=_TG_TIMEOUT)
        await asyncio.wait_for(client.send_message(discussion, comment, comment_to=post.id), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(5, 15))
        return True
    except Exception as e:
        if type(e).__name__ in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "activity comment %s", ref)
        return False


async def _act_forward(client, ref: str) -> bool:
    try:
        entity = await asyncio.wait_for(client.get_entity(ref), timeout=_TG_TIMEOUT)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=15), timeout=_TG_TIMEOUT)
        if not msgs:
            return False
        candidates = [m for m in msgs if m.media or (m.text and len(m.text or "") > 40)]
        msg = random.choice(candidates if candidates else list(msgs))
        await asyncio.wait_for(client.forward_messages("me", msg), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(2, 6))
        return True
    except Exception as e:
        if type(e).__name__ in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "activity forward %s", ref)
        return False


async def _act_vote(client, ref: str) -> bool:
    try:
        from telethon.tl.functions.messages import SendVoteRequest
        from telethon.tl.types import MessageMediaPoll

        entity = await asyncio.wait_for(client.get_entity(ref), timeout=_TG_TIMEOUT)
        msgs = await asyncio.wait_for(client.get_messages(entity, limit=25), timeout=_TG_TIMEOUT)
        polls = [
            m
            for m in msgs
            if isinstance(m.media, MessageMediaPoll) and not m.media.poll.closed
        ]
        if not polls:
            return False
        msg = random.choice(polls)
        options = msg.media.poll.answers
        if not options:
            return False
        chosen = random.choice(options)
        await asyncio.wait_for(client(
            SendVoteRequest(peer=entity, msg_id=msg.id, options=[chosen.option])
        ), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(2, 5))
        return True
    except Exception as e:
        if type(e).__name__ in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "activity vote %s", ref)
        return False


async def _act_view_profile(client, ref: str) -> bool:
    try:
        from telethon.tl.functions.channels import GetFullChannelRequest

        entity = await asyncio.wait_for(client.get_entity(ref), timeout=_TG_TIMEOUT)
        await asyncio.wait_for(client(GetFullChannelRequest(entity)), timeout=_TG_TIMEOUT)
        await asyncio.sleep(random.uniform(3, 7))
        return True
    except Exception as e:
        if type(e).__name__ in _FATAL_ERRORS:
            raise
        log_exc_swallow(log, "activity view_profile %s", ref)
        return False


async def run_resource_activity_session(pool: asyncpg.Pool, session: dict,
                                       journal=None, *, deadline: float | None = None,
                                       start_at: int = 0) -> dict:
    """
    Выполняет один день активности в ресурсах для всех аккаунтов сессии.
    Возвращает {'actions_done', 'actions_ok', 'actions_fail', 'completed'}.

    `journal(acc_id, action, ref, success, error)` — запись действия в журнал
    операции, когда день идёт через очередь (S1, services/activity_turn.py).

    `deadline` (time.monotonic) — срок операции дня в очереди: к сроку новый
    аккаунт не начинается, начатый останавливается после текущего действия, и
    итог несёт `next_acc` — с какого аккаунта продолжить следующей операцией.
    День при этом не засчитывается (current_day и last_run_at не меняются).
    `start_at` — с какого аккаунта начать (продолжение дня).
    """
    from services import account_manager

    sess_id = session["id"]
    owner_id = session["owner_id"]
    acc_ids: list = session.get("account_ids") or []
    res_refs: list = session.get("resource_refs") or []
    profile = session.get("profile_type", "mixed")
    daily = session.get("daily_actions", 8)
    target_d = session.get("target_days", 14)
    current_d = session.get("current_day", 0)

    if not acc_ids:
        log.warning("activity_session %d: no accounts", sess_id)
        return {
            "actions_done": 0,
            "actions_ok": 0,
            "actions_fail": 0,
            "completed": False,
        }

    resources = await get_own_resources(pool, owner_id, res_refs if res_refs else None)
    if not resources:
        log.warning(
            "activity_session %d: no resources found for owner=%d", sess_id, owner_id
        )
        return {
            "actions_done": 0,
            "actions_ok": 0,
            "actions_fail": 0,
            "completed": False,
        }

    actions_per_acc = max(1, daily // len(acc_ids))
    total_ok = 0
    total_fail = 0
    next_acc: int | None = None

    def _late() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    for idx, acc_id in enumerate(acc_ids):
        if idx < start_at:
            continue
        if _late():
            next_acc = idx
            break
        # Атомарный захват: одна сессия не должна коннектиться активити-циклом И
        # операцией одновременно = AUTH_KEY_DUPLICATED. Захватываем ДО коннекта,
        # освобождаем в finally; занятый операцией аккаунт пропускаем.
        _opw = None
        _act_leased = True
        try:
            from services import op_worker as _opw_mod
            _opw = _opw_mod
            # Аккаунт ждёт рабочая операция — фоновое оживление уступает.
            _act_leased = (not _opw.account_wanted_by_operation(int(acc_id))
                           and await _opw.try_claim_account(int(acc_id)))
        except Exception:
            _opw = None
            _act_leased = True  # op_worker недоступен — best-effort
        if not _act_leased:
            continue

        # Весь пост-захватный путь — под одним try с release в finally. Раньше
        # get_account_for_telethon и _make_client стояли ВНЕ try: исключение в
        # них (сбой БД, битая сессия) уводило аккаунт мимо release — он залипал
        # «занятым» в _accounts_in_use до рестарта процесса, а renew_leases
        # продлевал его аренду вечно (корень «весь флот занят без операций»).
        client = None
        try:
            acc_row = await db.get_account_for_telethon(pool, acc_id)
            if not acc_row or not acc_row["session_str"]:
                continue

            device = dict(acc_row) if acc_row["device_model"] else None
            client = account_manager._make_client(acc_row["session_str"], device)

            flood_multiplier = 1.0
            base_delay = random.uniform(12, 35)

            await asyncio.wait_for(client.connect(), timeout=15)

            for i in range(actions_per_acc):
                if i and _late():
                    next_acc = idx + 1
                    break
                action = _pick_action(profile)
                resource = resources[i % len(resources)]
                ref = resource["ref"]
                success = False
                error_str: Optional[str] = None
                t0 = time.monotonic()

                try:
                    if action == "read_resource":
                        success = await asyncio.wait_for(
                            _act_read(client, ref), timeout=60
                        )
                    elif action == "mark_read":
                        success = await asyncio.wait_for(
                            _act_mark_read(client, ref), timeout=30
                        )
                    elif action == "send_reaction":
                        success = await asyncio.wait_for(
                            _act_react(client, ref), timeout=30
                        )
                    elif action == "send_comment":
                        success = await asyncio.wait_for(
                            _act_comment(client, ref), timeout=90
                        )
                    elif action == "forward_to_saved":
                        success = await asyncio.wait_for(
                            _act_forward(client, ref), timeout=60
                        )
                    elif action == "vote_poll":
                        success = await asyncio.wait_for(
                            _act_vote(client, ref), timeout=30
                        )
                    elif action == "view_profile":
                        success = await asyncio.wait_for(
                            _act_view_profile(client, ref), timeout=30
                        )
                    else:
                        success = True

                except asyncio.TimeoutError:
                    error_str = "timeout"
                    success = False
                except Exception as exc:
                    etype = type(exc).__name__
                    if etype in _FATAL_ERRORS:
                        raise
                    error_str = str(exc)[:150]
                    if etype == "FloodWaitError":
                        seconds = getattr(exc, "seconds", 60)
                        # Пейсинг замедляется только внутри этой сессии, а о
                        # паузе обязан знать весь продукт: иначе следующая
                        # подсистема возьмёт аккаунт как спокойный.
                        from services import flood_engine as _fe

                        await _fe.note_flood(pool, acc_id, exc, "activity")
                        flood_multiplier = min(flood_multiplier * 2, 8.0)
                        log.warning(
                            "activity_session %d FloodWait %ds, multiplier=%.1f",
                            sess_id,
                            seconds,
                            flood_multiplier,
                        )
                        await asyncio.sleep(min(seconds, 300))
                    success = False

                dur_s = time.monotonic() - t0

                try:
                    await pool.execute(
                        """INSERT INTO resource_activity_log
                           (session_id, account_id, action_type, resource_ref, success, error)
                           VALUES ($1,$2,$3,$4,$5,$6)""",
                        sess_id,
                        acc_id,
                        action,
                        ref,
                        success,
                        error_str,
                    )
                except Exception as e:
                    log_exc_swallow(log, "run_resource_activity_session: update operation")
                if journal is not None:
                    await journal(int(acc_id), action, ref, success, error_str)

                # Действие в суточный бюджет аккаунта (аудит 22.12.2026): оживление
                # шло мимо operation_audit, и filter_within_budget его не видел.
                budget_action = _BUDGET_ACTION.get(action)
                if success and budget_action:
                    from services import account_budget
                    await account_budget.record_actions(
                        pool, int(owner_id), int(acc_id), budget_action)

                try:
                    from services import infra_memory

                    infra_memory.record_account_op(
                        acc_id, "resource_activity", success, duration_s=dur_s
                    )
                except Exception as e:
                    log_exc_swallow(log, "run_resource_activity_session: record_account_op")

                if success:
                    total_ok += 1
                else:
                    total_fail += 1

                if i < actions_per_acc - 1:
                    pause = base_delay * flood_multiplier
                    if (i + 1) % 4 == 0:
                        pause = max(pause * 2, 60.0)
                    from services.account_warmer import _pause_or_yield
                    if await _pause_or_yield(acc_id, pause + random.uniform(-5, 15)):
                        log.info("activity_session acc=%d нужен операции — уступаем сессию",
                                 acc_id)
                        break

        except Exception as exc:
            etype = type(exc).__name__
            log.warning("activity_session acc=%d: %s: %s", acc_id, etype, exc)
            if etype in _FATAL_ERRORS:
                try:
                    await pool.execute(
                        "UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", acc_id
                    )
                except Exception as e:
                    log_exc_swallow(log, "run_resource_activity_session")
        finally:
            if client is not None:
                try:
                    await asyncio.wait_for(client.disconnect(), timeout=5)
                except Exception:
                    log_exc_swallow(log, "run_resource_activity_session: disconnect")
            # Возвращаем аккаунт арбитру — иначе он «зомби» до реконсилера.
            if _opw and _act_leased:
                try:
                    await _opw.release_accounts([int(acc_id)])
                except Exception:
                    log_exc_swallow(log, "run_resource_activity_session: release")

        if next_acc is not None:
            break
        if idx < len(acc_ids) - 1 and not _late():
            await asyncio.sleep(random.uniform(20, 60))

    if next_acc is not None and next_acc < len(acc_ids):
        log.info("activity_session %d: срок операции дня, продолжение с аккаунта %d/%d",
                 sess_id, next_acc + 1, len(acc_ids))
        return {"actions_done": total_ok + total_fail, "actions_ok": total_ok,
                "actions_fail": total_fail, "completed": False, "next_acc": next_acc}

    new_day = current_d + 1
    completed = new_day >= target_d
    new_status = "completed" if completed else "active"

    # Статус НЕ затирается безусловной записью в конце прогона. Один день
    # активности — это часы: пауза между действиями 20–60 секунд, действий у
    # каждого аккаунта до восьми, аккаунтов несколько. Владелец, нажавший
    # «Пауза» посреди прогона (из бота или из мини-аппа), получал назад
    # 'active', и на следующем витке фонового цикла его собственные каналы
    # опять обходили аккаунтами — то есть кнопка паузы не работала вовсе.
    # Прогресс (день, время) пишется как раньше: прогресс — не статус.
    await pool.execute(
        """UPDATE resource_activity_sessions
           SET current_day=$1,
               last_run_at=NOW(),
               status=CASE WHEN status IN ('paused','cancelled','stopped')
                           THEN status ELSE $2 END
           WHERE id=$3""",
        new_day,
        new_status,
        sess_id,
    )

    log.info(
        "activity_session %d day=%d/%d ok=%d fail=%d completed=%s",
        sess_id,
        new_day,
        target_d,
        total_ok,
        total_fail,
        completed,
    )
    return {
        "actions_done": total_ok + total_fail,
        "actions_ok": total_ok,
        "actions_fail": total_fail,
        "completed": completed,
    }


def via_queue() -> bool:
    """День активности ставится в очередь операций (S1)? Рубильник
    ACTIVITY_VIA_QUEUE, по умолчанию включён (23.12: операция дня кончается за
    35 минут, чистые дни список операций прячет); «0», «false», «no» или «off»
    возвращают старый цикл."""
    from config import env_text
    return env_text("ACTIVITY_VIA_QUEUE", "").strip().lower() not in ("0", "false", "no", "off")


async def enqueue_day(pool: asyncpg.Pool, session: dict) -> int | None:
    """Поставить день активности сессии в очередь операций: одна живая на
    сессию, плановая (без уведомлений владельцу, как такт фермы)."""
    from services import op_status, operation_bus
    sid, owner_id = int(session["id"]), int(session["owner_id"])
    if await pool.fetchval(
            "SELECT 1 FROM operation_queue WHERE owner_id=$1 AND op_type='resource_activity' "
            "AND status = ANY($2::text[]) AND params->>'session_id' = $3 LIMIT 1",
            owner_id, sorted(op_status.IN_FLIGHT), str(sid)):
        return None
    try:
        return await operation_bus.submit(
            pool, owner_id, "resource_activity", {"session_id": sid, "scheduled": True},
            label=f"Активность в своих ресурсах: день {int(session.get('current_day') or 0) + 1}")
    except Exception as e:
        log.warning("activity: день сессии %s не поставлен в очередь: %s", sid, e)
        return None


async def run_activity_loop(pool: asyncpg.Pool, interval_hours: int = 1) -> None:
    """Фоновый цикл: запускает активные сессии раз в сутки."""
    while True:
        try:
            rows = await pool.fetch(
                """SELECT * FROM resource_activity_sessions
                   WHERE status = 'active'
                     AND (last_run_at IS NULL
                          OR last_run_at < NOW() - INTERVAL '20 hours')""",
            )
            if rows:
                log.info("activity loop: found %d sessions to run", len(rows))
            for row in rows:
                if via_queue():
                    await enqueue_day(pool, dict(row))
                    continue
                await run_resource_activity_session(pool, dict(row))
                await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("activity loop error: %s", e)
        await asyncio.sleep(interval_hours * 3600)
