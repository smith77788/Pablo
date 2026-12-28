"""Фоновый цикл фермы отлёжки — «диспетчер», который сам ставит работу в очередь.

Каждые 5 минут:
  1. пересчёт готовности (warming → ready по правилу владельца: 21 день и
     ежедневные публикации; постинг после этого не прекращается);
  2. активные задания на создание → операция farm_create (одна живая на задание);
  3. владельцы с отлёжкой к сроку → операция farm_tend (одна живая на владельца,
     не чаще раза в 15 минут);
  4. заказы на выдачу: дособрать готовые ресурсы (auto_fill), затем операция
     farm_transfer (одна живая на заказ), если есть позиции к сроку или
     подтверждённые, из которых создателю пора выйти;
  5. раз в сутки — сводка владельцу.

Каждый проход продолжает ОДНУ постоянную операцию (на владельца, задание или
заказ), а не заводит новую строку: services/farm_standing_op.py.

Сам цикл в Telegram не ходит: всё, что касается аккаунтов, исполняет очередь
(аренда, «Стоп», сторож застоя — общие). Сбой одного владельца не роняет такт.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

from services import farm_standing_op
from services import resource_farm as rf

log = logging.getLogger(__name__)

_POLL_S = 300.0
_TEND_EVERY_S = 15 * 60


async def _live_op(pool, owner_id: int, op_type: str, key: str = "", value: int | None = None) -> bool:
    """Есть ли у владельца живая операция этого типа (с этим ключом в params)."""
    from services import op_status
    statuses = sorted(op_status.IN_FLIGHT)
    if key:
        return bool(await pool.fetchval(
            "SELECT 1 FROM operation_queue WHERE owner_id=$1 AND op_type=$2 "
            "AND status = ANY($3::text[]) AND params->>$4 = $5 LIMIT 1",
            owner_id, op_type, statuses, key, str(value)))
    return bool(await pool.fetchval(
        "SELECT 1 FROM operation_queue WHERE owner_id=$1 AND op_type=$2 "
        "AND status = ANY($3::text[]) LIMIT 1", owner_id, op_type, statuses))


async def _recent_op(pool, owner_id: int, op_type: str, seconds: float) -> bool:
    return bool(await pool.fetchval(
        "SELECT 1 FROM operation_queue WHERE owner_id=$1 AND op_type=$2 "
        "AND created_at > now() - make_interval(secs => $3) LIMIT 1",
        owner_id, op_type, float(seconds)))


async def _has_tend_work(pool, owner_id: int) -> bool:
    """Есть ли у владельца КОНКРЕТНАЯ работа для такта отлёжки.

    Жалоба владельца: ферма каждые 15 минут создаёт «Ферма: отлёжка», которая
    «завершена», но не сделала ничего («пустые операции, которые ничего не
    делают»). Такт запускался по любому ресурсу владельца, а живость (вступления,
    просмотры, реплики) в такте — вероятностная: почти каждый бросок кубика —
    ничего. Поэтому операцию заводим ТОЛЬКО под конкретную работу, а живость
    едет попутно в тех тактах, что уже запущены ради неё.

    Конкретная работа = то, что исполнитель (exec_tend/_maintain) реально
    делает, а не «может быть»: пост канала/группы к сроку, пост бота к сроку,
    бот без канала-хозяина (ему нужен подвес) или ресурс, которому пора на
    суточную проверку живости. Предикаты ОБЯЗАНЫ совпадать с выборками
    exec_tend/_maintain — стережёт
    tests/test_farm_tend_precheck_matches_executor.py.
    """
    return bool(await pool.fetchval(
        """SELECT 1 WHERE
             EXISTS (SELECT 1 FROM farm_resources
                      WHERE owner_id=$1 AND kind IN ('channel','group')
                        AND status IN ('warming','ready','reserved')
                        AND next_post_at <= now() AND tg_id IS NOT NULL)
          OR EXISTS (SELECT 1 FROM farm_resources
                      WHERE owner_id=$1 AND kind='bot'
                        AND status IN ('warming','ready','reserved')
                        AND next_post_at <= now())
          OR EXISTS (SELECT 1 FROM farm_resources
                      WHERE owner_id=$1 AND kind='bot' AND host_resource_id IS NULL
                        AND bot_username IS NOT NULL
                        AND status IN ('warming','ready','reserved'))
          OR EXISTS (SELECT 1 FROM farm_resources
                      WHERE owner_id=$1 AND kind IN ('channel','group')
                        AND status IN ('warming','ready','reserved')
                        AND creator_acc_id > 0 AND tg_id <> 0
                        AND (alive_checked_at IS NULL
                             OR alive_checked_at < now() - interval '24 hours'))
          OR EXISTS (SELECT 1 FROM rl_requests
                      WHERE owner_id=$1 AND (status='pending' AND not_before <= now()
                         OR status='running' AND started_at < now() - interval '30 minutes'))""",
        owner_id))


async def _submit(pool, owner_id: int, op_type: str, params: dict, label: str) -> int | None:
    # Все операции этого цикла ставит сам цикл, а не владелец, поэтому в params
    # у них "scheduled": True. По этому флагу исполнитель не шлёт «принята
    # исполнителем» и пустой отчёт «завершена… постов: 0» каждые 15 минут
    # (жалоба: «бешеный спам одинаковыми уведомлениями»). Об итоге владелец
    # узнаёт, только когда исполнитель вернул notify_owner или операция упала.
    from services import operation_bus
    try:
        return await operation_bus.submit(pool, owner_id, op_type, params, label=label)
    except PermissionError as e:
        log.info("resource_farm_runner: %s для %s не поставлена: %s", op_type, owner_id, e)
    except Exception:
        log.exception("resource_farm_runner: submit %s owner=%s", op_type, owner_id)
    return None


async def run_once(pool, bot=None) -> dict:
    stats = {"ready": 0, "create": 0, "tend": 0, "transfer": 0, "filled": 0}
    try:
        stats["ready"] = await rf.refresh_readiness(pool)
    except Exception:
        log.exception("resource_farm_runner: пересчёт готовности")

    for j in await pool.fetch("SELECT id, owner_id FROM farm_create_jobs WHERE status='active'"):
        try:
            if not await farm_standing_op.busy(pool, j["owner_id"], "farm_create", j["id"]):
                if await _submit(pool, j["owner_id"], "farm_create", {"job_id": int(j["id"]), "scheduled": True},
                                 f"Ферма: создание (задание #{j['id']})"):
                    stats["create"] += 1
        except Exception:
            log.exception("resource_farm_runner: задание %s", j["id"])

    owners = await pool.fetch(
        """SELECT DISTINCT owner_id FROM farm_resources
            WHERE status IN ('warming','ready','reserved')
              AND (next_post_at <= now() + interval '10 minutes'
                   OR alive_checked_at IS NULL OR alive_checked_at < now() - interval '24 hours')
           UNION SELECT owner_id FROM rl_requests WHERE status IN ('pending','running')""")
    for o in owners:
        oid = int(o["owner_id"])
        try:
            if await farm_standing_op.busy(pool, oid, "farm_tend") or await _recent_op(pool, oid, "farm_tend", _TEND_EVERY_S):
                continue
            # Не заводим операцию, если конкретной работы нет: пустая «отлёжка»
            # каждые 15 минут засоряла список операций владельца.
            if not await _has_tend_work(pool, oid):
                continue
            if await _submit(pool, oid, "farm_tend", {"scheduled": True}, "Ферма: отлёжка"):
                stats["tend"] += 1
        except Exception:
            log.exception("resource_farm_runner: отлёжка owner=%s", oid)

    for order in await pool.fetch("SELECT id, owner_id, auto_fill FROM farm_orders WHERE status='running'"):
        oid, ordid = int(order["owner_id"]), int(order["id"])
        try:
            if order["auto_fill"]:
                stats["filled"] += await rf.fill_order(pool, oid, ordid)
            due = await pool.fetchval(
                """SELECT 1 FROM farm_order_items i JOIN farm_resources r ON r.id=i.resource_id
                    WHERE i.order_id=$1 AND (
                          (i.status IN ('planned','awaiting_join') AND i.next_attempt_at <= now() + interval '10 minutes')
                       OR i.status='transferring'
                       OR (i.status='confirmed' AND NOT r.creator_left AND r.kind <> 'bot'))
                    LIMIT 1""", ordid)
            if due and not await farm_standing_op.busy(pool, oid, "farm_transfer", ordid):
                if await _submit(pool, oid, "farm_transfer", {"order_id": ordid, "scheduled": True},
                                 f"Ферма: выдача (заказ #{ordid})"):
                    stats["transfer"] += 1
            elif not due:
                from services.resource_farm_ops import _maybe_finish_order
                await _maybe_finish_order(pool, oid, ordid)
        except Exception:
            log.exception("resource_farm_runner: заказ %s", ordid)

    if bot is not None:
        try:
            await _daily_digest(pool, bot)
        except Exception:
            log.exception("resource_farm_runner: сводка")
    return stats


async def digest_text(pool, owner_id: int) -> str:
    s = await rf.summary(pool, owner_id)
    t = s["totals"]
    lines = ["🌾 <b>Ферма отлёжки — сводка</b>"]
    for kind in rf.KINDS:
        k = s["by_kind"][kind]
        if not any(k.values()):
            continue
        lines.append(
            f"{rf.KIND_LABELS[kind]}ы: отлёживается {k['warming']}, готово {k['ready']} "
            f"(от месяца {s['ready_age'][kind]['m1']}, от года {s['ready_age'][kind]['y1']}), "
            f"в заказах {k['reserved'] + k['transferring']}, передано {k['transferred'] + k['confirmed']}")
    if t.get("failed"):
        lines.append(f"⚠️ С ошибкой: {t['failed']}")
    # A scheduled receipt confirms queue placement only. Even after its slot
    # passes, the journal does not prove Telegram published the message.
    counts = await pool.fetchrow(
        """SELECT count(*) FILTER (WHERE scheduled IS NOT TRUE AND source IS DISTINCT FROM 'heartbeat'
                                      AND posted_at <= now()) AS publications,
                  count(*) FILTER (WHERE source='heartbeat' AND posted_at <= now()) AS bot_checks,
                  count(*) FILTER (WHERE scheduled AND source IS DISTINCT FROM 'heartbeat'
                                      AND posted_at <= now()) AS scheduled_due,
                  count(*) FILTER (WHERE scheduled AND source IS DISTINCT FROM 'heartbeat'
                                      AND posted_at > now()) AS scheduled_ahead
             FROM farm_post_log
            WHERE owner_id=$1 AND ok AND posted_at > now() - interval '24 hours'""",
        owner_id,
    )
    lines.append(f"Публикаций за сутки (по журналу): {counts['publications']}")
    lines.append(f"Успешных проверок ботов за сутки: {counts['bot_checks']}")
    if counts["scheduled_due"]:
        lines.append(f"Срок по расписанию наступил за сутки (публикация не проверена): {counts['scheduled_due']}")
    if counts["scheduled_ahead"]:
        lines.append(f"Подтверждённых записей в будущем расписании: {counts['scheduled_ahead']}")
    waiting = await pool.fetchval(
        "SELECT count(*) FROM farm_order_items WHERE owner_id=$1 AND status='transferred'", owner_id)
    if waiting:
        lines.append(f"📥 Ждут вашего подтверждения получения: {int(waiting)}")
    joins = await pool.fetchval(
        "SELECT count(*) FROM farm_order_items WHERE owner_id=$1 AND status='awaiting_join'", owner_id)
    if joins:
        lines.append(f"🔗 Ждут вступления получателя по ссылке: {int(joins)}")
    return "\n".join(lines)


async def _daily_digest(pool, bot) -> None:
    from database import db
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    hour = datetime.now(timezone.utc).hour
    if hour < 6:  # утренняя сводка, не ночью
        return
    owners = await pool.fetch(
        "SELECT DISTINCT owner_id FROM farm_resources WHERE status <> 'creating'")
    for o in owners:
        oid = int(o["owner_id"])
        claimed = await pool.fetchval(
            "INSERT INTO farm_digest_log(owner_id, day) VALUES($1, CURRENT_DATE) "
            "ON CONFLICT DO NOTHING RETURNING owner_id", oid)
        if not claimed:
            continue
        await db.notify_if_enabled(
            pool, bot, oid, "op_complete", await digest_text(pool, oid),
            dedup_key=f"farm_digest:{today}")


async def run(pool, bot) -> None:
    log.info("resource_farm_runner: ферма отлёжки запущена")
    await asyncio.sleep(30)
    while True:
        try:
            stats = await run_once(pool, bot)
            if any(stats.values()):
                log.info("resource_farm_runner: %s", json.dumps(stats, ensure_ascii=False))
        except Exception:
            log.exception("resource_farm_runner: такт упал, продолжаем")
        await asyncio.sleep(_POLL_S)
