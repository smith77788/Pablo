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


def panel_failure_message(may_write: bool) -> str:
    """A failed readback is not proof that the control had no effect."""
    if may_write:
        return "Не удалось подтвердить результат. Обновите экран и проверьте состояние перед повтором."
    return "Не удалось загрузить экран. Обновите его."


def _count(result) -> int:
    tail = str(result or "").rsplit(" ", 1)[-1]
    return int(tail) if tail.isdigit() else 0


async def _status(pool, op_id: int, owner_id: int):
    return await pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1 AND owner_id=$2", op_id, owner_id)


async def request_pause(pool, op_id: int, owner_id: int):
    # Decide from the owner row the UPDATE actually obtained. A worker can
    # recover a running row to pending or finish it while we wait for its lock.
    return await pool.fetchrow(
        """UPDATE operation_queue
               SET status=CASE WHEN status='pending' THEN 'paused' ELSE status END,
                   acct_wait_since=CASE WHEN status='pending' THEN NULL ELSE acct_wait_since END,
                   pause_requested=CASE WHEN status='running' THEN TRUE ELSE pause_requested END
             WHERE id=$1 AND owner_id=$2 AND status IN ('pending','running')
             RETURNING status, op_type""", op_id, owner_id)


async def pause(pool, op_id: int, owner_id: int) -> tuple[bool, str]:
    row = await request_pause(pool, op_id, owner_id)
    if row:
        if row["status"] == op_status.PAUSED:
            return True, "Операция приостановлена."
        if row["op_type"] in op_status.PAUSE_AT_PASS_END_OPS:
            return True, ("Рассылка уже идёт: текущий проход доиграет, "
                          "дальше она встанет на паузу.")
        return True, ("Пауза запрошена. Операция остановится, когда исполнитель "
                      "закончит текущее действие (обычно до минуты).")
    cur = await _status(pool, op_id, owner_id)
    if cur is None:
        return False, "Операция не найдена."
    return False, f"Операцию нельзя приостановить: она {op_status.label(cur)}."


async def resume_one_transition(pool, op_id: int, owner_id: int) -> str | None:
    """Resume exactly one owned row, including a pause settling concurrently.

    PostgreSQL rechecks this predicate on the current row after a conflicting
    UPDATE. Both sides of the running-to-paused handoff are eligible; a
    cancellation, completion, or cleared pause flag is not.
    """
    row = await pool.fetchrow(
        """UPDATE operation_queue
              SET status=CASE WHEN status='paused' THEN 'pending' ELSE status END,
                  acct_wait_since=CASE WHEN status='paused' THEN NULL ELSE acct_wait_since END,
                  pause_requested=FALSE
           WHERE id=$1 AND owner_id=$2
             AND (status='paused' OR (status='running' AND pause_requested IS TRUE))
           RETURNING status""", op_id, owner_id)
    return row["status"] if row else None


async def resume(pool, op_id: int, owner_id: int) -> tuple[bool, str]:
    resumed = await resume_one_transition(pool, op_id, owner_id)
    if resumed == op_status.PENDING:
        return True, "Операция возвращена в очередь."
    if resumed == op_status.RUNNING:
        return True, "Пауза отменена: операция продолжит работу."
    cur = await _status(pool, op_id, owner_id)
    if cur is None:
        return False, "Операция не найдена."
    return False, f"Операция не на паузе: она {op_status.label(cur)}."


async def request_run_now(pool, op_id: int, owner_id: int):
    """Clear only an owned, future, apparently untouched schedule.

    Runtime retries and protective waits also use scheduled_for. Do not clear
    an existing claim, wait, pause, approval gate or diagnostic state.
    """
    return await pool.fetchrow(
        """UPDATE operation_queue SET scheduled_for=NULL
           WHERE id=$1 AND owner_id=$2 AND status='pending'
             AND scheduled_for > statement_timestamp()
             AND requires_approval IS NOT TRUE AND pause_requested IS NOT TRUE
             AND acct_wait_since IS NULL AND claimed_by IS NULL
             AND COALESCE(last_error,'')='' AND COALESCE(retry_count,0)=0
           RETURNING id""", op_id, owner_id)


async def run_now(pool, op_id: int, owner_id: int) -> tuple[bool, str]:
    if await request_run_now(pool, op_id, owner_id):
        return True, "Расписание снято. Операция ждёт исполнителя в очереди."
    cur = await _status(pool, op_id, owner_id)
    if cur is None:
        return False, "Операция не найдена."
    if cur == op_status.PENDING:
        return False, "Время не изменено: ручной запуск для этой операции недоступен."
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


_BULK_FLAG_RECEIPT = (
    " RETURNING status) SELECT count(*) FILTER (WHERE status='running') AS running, "
    "count(*) FILTER (WHERE status IS DISTINCT FROM 'running') AS other FROM changed"
)


async def pause_all(pool, owner_id: int) -> tuple[bool, str]:
    async with pool.acquire() as conn, conn.transaction():
        paused = _count(await conn.execute(
            "UPDATE operation_queue SET status='paused', acct_wait_since=NULL "
            "WHERE owner_id=$1 AND status='pending'", owner_id))
        # Count only the committed flag changes, using each updated row's state.
        # A newly paused row can also receive a flag; do not call it running.
        receipt = await conn.fetchrow(
            "WITH changed AS (UPDATE operation_queue SET pause_requested=TRUE "
            f"WHERE owner_id=$1 AND status IN {op_status.sql_in_flight_list()} "
            "AND NOT pause_requested" + _BULK_FLAG_RECEIPT, owner_id)
    if not paused and not receipt["running"] and not receipt["other"]:
        return False, "Приостанавливать нечего: в очереди нет живых операций."
    parts = []
    if paused:
        parts.append(f"приостановлено в очереди: {paused}")
    if receipt["running"]:
        parts.append(f"запросов паузы для выполняющихся: {receipt['running']}")
    if receipt["other"]:
        parts.append(f"запросов паузы для других операций: {receipt['other']}")
    return True, "Готово, " + "; ".join(parts) + "."


async def resume_all(pool, owner_id: int) -> tuple[bool, str]:
    async with pool.acquire() as conn, conn.transaction():
        resumed = _count(await conn.execute(
            "UPDATE operation_queue SET status='pending', acct_wait_since=NULL, "
            "pause_requested=FALSE WHERE owner_id=$1 AND status='paused'", owner_id))
        receipt = await conn.fetchrow(
            "WITH changed AS (UPDATE operation_queue SET pause_requested=FALSE "
            "WHERE owner_id=$1 AND pause_requested" + _BULK_FLAG_RECEIPT, owner_id)
    if not resumed and not receipt["running"] and not receipt["other"]:
        return False, "Возобновлять нечего: приостановленных операций нет."
    parts = []
    if resumed:
        parts.append(f"возвращено в очередь: {resumed}")
    if receipt["running"]:
        parts.append(f"снято запросов паузы у выполняющихся: {receipt['running']}")
    if receipt["other"]:
        parts.append(f"снято запросов паузы у других операций: {receipt['other']}")
    return True, "Готово, " + "; ".join(parts) + "."


ACTIONS = {
    "pause": pause,
    "resume": resume,
    "run_now": run_now,
    "approve": approve,
    "cancel": cancel,
}

# Необратимые или запускающие реальную работу действия требуют второго нажатия.
CONFIRM = frozenset({"cancel", "approve", "run_now"})
CONFIRM_TEXT = {
    "run_now": ("Запустить сейчас операцию #{id}?\n\nРасписание будет снято только для "
                "доступной операции. Она останется в очереди до готовности исполнителя."),
    "cancel": ("Отменить операцию #{id}?\n\nОтмена необратима: операция остановится, "
               "уже сделанное останется, продолжить её будет нельзя."),
    "approve": ("Подтвердить операцию #{id}?\n\nПосле подтверждения она встанет в очередь "
                "и начнёт работать с реальными аккаунтами."),
}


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
            if (get("scheduled_for") and not get("requires_approval") and not get("pause_requested")
                    and not get("acct_wait_since") and not get("claimed_by")
                    and not get("last_error") and not get("retry_count")):
                acts.append("run_now")
        return acts + ["cancel"]
    return []
