"""Управление своей операцией владельцем — для поверхностей бота.

Пульт в любом чате (bot/handlers/inline_panel.py) даёт владельцу те же
кнопки, что и экран операции в мини-аппе: пауза, продолжить, запустить
сейчас, подтвердить, отменить. Семантика здесь ровно та же, что у ручек
`services/mini_app_operations.py` (pause_operation, resume_operation,
run_now_operation, pause_operations, resume_operations) и у экрана апрува
(`bot/handlers/approval_flow.py`):

  * каждый запрос скоупится по owner_id в самом UPDATE, а не проверкой до него:
    между SELECT и UPDATE операция успевает сменить статус;
  * идущую операцию пауза не рвёт, а ставит `pause_requested` — исполнитель
    снимает проход сам (op_worker._enforce_owner_stops);
  * возобновление не трогает scheduled_for (см.
    tests/test_resume_keeps_the_scheduled_time.py) и снимает acct_wait_since;
  * отмена идёт только через единственную дверь `operation_bus.cancel`.

Каждая функция возвращает (ok, сообщение для владельца) — по-русски, без
внутренних кодов: сообщение уходит во всплывающее окно Telegram.
"""
from __future__ import annotations

import logging

from services import op_status

log = logging.getLogger(__name__)


def _count(result) -> int:
    tail = str(result or "").rsplit(" ", 1)[-1]
    return int(tail) if tail.isdigit() else 0


async def _status(pool, op_id: int, owner_id: int):
    return await pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1 AND owner_id=$2", op_id, owner_id)


async def pause(pool, op_id: int, owner_id: int) -> tuple[bool, str]:
    row = await pool.fetchrow(
        """UPDATE operation_queue SET status='paused', acct_wait_since=NULL
           WHERE id=$1 AND owner_id=$2 AND status='pending'
           RETURNING id""", op_id, owner_id)
    if row:
        return True, "Операция приостановлена."
    cur = await _status(pool, op_id, owner_id)
    if cur is None:
        return False, "Операция не найдена."
    if cur == op_status.RUNNING:
        op_type = await pool.fetchval(
            "UPDATE operation_queue SET pause_requested=TRUE "
            "WHERE id=$1 AND owner_id=$2 AND status NOT IN "
            f"{op_status.sql_terminal_list()} RETURNING op_type", op_id, owner_id)
        if op_type is None:
            return False, "Операция уже завершилась."
        if op_type in op_status.PAUSE_AT_PASS_END_OPS:
            return True, ("Рассылка уже идёт: текущий проход доиграет, "
                          "дальше она встанет на паузу.")
        return True, ("Пауза запрошена. Операция остановится, когда исполнитель "
                      "закончит текущее действие (обычно до минуты).")
    return False, f"Операцию нельзя приостановить: она {op_status.label(cur)}."


async def resume(pool, op_id: int, owner_id: int) -> tuple[bool, str]:
    row = await pool.fetchrow(
        """UPDATE operation_queue
              SET status='pending', acct_wait_since=NULL, pause_requested=FALSE
           WHERE id=$1 AND owner_id=$2 AND status='paused'
           RETURNING id""", op_id, owner_id)
    if row:
        return True, "Операция возвращена в очередь."
    cur = await _status(pool, op_id, owner_id)
    if cur is None:
        return False, "Операция не найдена."
    if cur == op_status.RUNNING:
        unmarked = await pool.fetchval(
            "UPDATE operation_queue SET pause_requested=FALSE "
            "WHERE id=$1 AND owner_id=$2 AND pause_requested RETURNING id", op_id, owner_id)
        if unmarked:
            return True, "Пауза отменена: операция продолжит работу."
    return False, f"Операция не на паузе: она {op_status.label(cur)}."


async def run_now(pool, op_id: int, owner_id: int) -> tuple[bool, str]:
    row = await pool.fetchrow(
        """UPDATE operation_queue SET scheduled_for=NULL
           WHERE id=$1 AND owner_id=$2 AND status='pending'
           RETURNING id""", op_id, owner_id)
    if row:
        return True, "Запуск без ожидания: исполнитель возьмёт операцию в ближайшие секунды."
    cur = await _status(pool, op_id, owner_id)
    if cur is None:
        return False, "Операция не найдена."
    return False, f"Сейчас запустить нельзя: операция {op_status.label(cur)}."


async def approve(pool, op_id: int, owner_id: int) -> tuple[bool, str]:
    row = await pool.fetchrow(
        """UPDATE operation_queue
              SET requires_approval=FALSE, approved_at=now(), approved_by=$2, status='pending'
           WHERE id=$1 AND owner_id=$2 AND status='waiting_approval'
           RETURNING id""", op_id, owner_id)
    if row:
        return True, "Операция подтверждена и поставлена в очередь."
    cur = await _status(pool, op_id, owner_id)
    if cur is None:
        return False, "Операция не найдена."
    return False, f"Подтверждение уже не нужно: операция {op_status.label(cur)}."


async def cancel(pool, op_id: int, owner_id: int) -> tuple[bool, str]:
    from services import operation_bus

    if await operation_bus.cancel(pool, op_id, owner_id):
        return True, "Операция отменена."
    cur = await _status(pool, op_id, owner_id)
    if cur is None:
        return False, "Операция не найдена."
    return False, f"Отменить нельзя: операция уже {op_status.label(cur)}."


async def update_bulk_pause_intent(conn, owner_id: int, pause: bool) -> tuple[int, int]:
    """Count all changed markers and the running subset from the same write."""
    if pause:
        update = ("UPDATE operation_queue SET pause_requested=TRUE "
                  f"WHERE owner_id=$1 AND status IN {op_status.sql_in_flight_list()} "
                  "AND NOT pause_requested")
    else:
        update = ("UPDATE operation_queue SET pause_requested=FALSE "
                  "WHERE owner_id=$1 AND pause_requested")
    counts = await conn.fetchrow(
        f"WITH marked AS ({update} RETURNING status) "
        "SELECT count(*) AS total, count(*) FILTER (WHERE status='running') AS running "
        "FROM marked", owner_id)
    return counts["total"], counts["running"]


async def pause_all(pool, owner_id: int) -> tuple[bool, str]:
    async with pool.acquire() as conn, conn.transaction():
        paused = _count(await conn.execute(
            "UPDATE operation_queue SET status='paused', acct_wait_since=NULL "
            "WHERE owner_id=$1 AND status='pending'", owner_id))
        marked, running = await update_bulk_pause_intent(conn, owner_id, True)
    if not paused and not marked:
        return False, "Приостанавливать нечего: в очереди нет живых операций."
    parts = []
    if paused:
        parts.append(f"приостановлено в очереди: {paused}")
    if running:
        parts.append(f"запросов на паузу для идущих: {running}")
    if not parts:
        parts.append("сохранены отметки паузы")
    return True, "Готово, " + "; ".join(parts) + "."


async def resume_all(pool, owner_id: int) -> tuple[bool, str]:
    async with pool.acquire() as conn, conn.transaction():
        resumed = _count(await conn.execute(
            "UPDATE operation_queue SET status='pending', acct_wait_since=NULL, "
            "pause_requested=FALSE WHERE owner_id=$1 AND status='paused'", owner_id))
        unmarked, running = await update_bulk_pause_intent(conn, owner_id, False)
    if not resumed and not unmarked:
        return False, "Возобновлять нечего: приостановленных операций нет."
    parts = []
    if resumed:
        parts.append(f"возвращено в очередь: {resumed}")
    if running:
        parts.append(f"у идущих отменён запрос на паузу: {running}")
    if not parts:
        parts.append("сняты отметки паузы")
    return True, "Готово, " + "; ".join(parts) + "."


ACTIONS = {
    "pause": pause,
    "resume": resume,
    "run_now": run_now,
    "approve": approve,
    "cancel": cancel,
}

# Необратимые или запускающие реальную работу действия требуют второго нажатия.
CONFIRM = frozenset({"cancel", "approve"})


def available(row) -> list[str]:
    """Какие действия честно доступны операции в её текущем состоянии."""
    if not row:
        return []
    status = op_status.normalize(row["status"])
    get = row.get if hasattr(row, "get") else (lambda k, d=None: row[k] if k in row else d)
    if status == op_status.WAITING_APPROVAL:
        return ["approve", "cancel"]
    if status == op_status.PAUSED:
        return ["resume", "cancel"]
    if status == op_status.RUNNING:
        return ["resume" if get("pause_requested") else "pause", "cancel"]
    if status in {op_status.PENDING, op_status.SCHEDULED}:
        acts = []
        if status == op_status.PENDING and get("requires_approval") and not get("approved_at"):
            return ["cancel"]
        if status == op_status.PENDING:
            acts.append("pause")
            if get("scheduled_for"):
                acts.append("run_now")
        return acts + ["cancel"]
    return []
