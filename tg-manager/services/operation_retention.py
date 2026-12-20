"""Уборка истории операций: общие оговорки и запросы удаления.

Каждое удаление завершённых операций обязано сохранять две вещи:

* источник остановленной рассылки (``BROADCAST_STOP_SOURCE_RETENTION_SQL``):
  на его журнал опирается отмена и повтор;
* источник живого повтора: удаление строки каскадно удаляет её журнал;
* строку, итог которой ещё не сохранён (``PENDING_OPERATION_RECEIPT_RETENTION_SQL``):
  пока ``dead_letter_receipt_due_at`` выставлен, а ``result`` пуст, журнал этой
  операции — единственное свидетельство сделанного.

Запросы живут здесь, а не в хендлерах: хендлеры заморожены по размеру
(deploy/scripts/code_quality_gate.py), и тонкий вызов из них не даёт
разойтись условиям уборки в боте, админке и Mini App.
"""
from __future__ import annotations

import asyncpg

from database.db import BROADCAST_STOP_SOURCE_RETENTION_SQL
from services import op_status

# Только для плановой уборки истории. Явное стирание владельцем и
# восстановление не должны наследовать это условие. Сохранённый итог снимает
# удержание.
PENDING_OPERATION_RECEIPT_RETENTION_SQL = (
    " AND (dead_letter_receipt_due_at IS NULL OR result IS NOT NULL)"
)


async def purge_week_old_operations(pool: asyncpg.Pool) -> int:
    """Админская уборка: завершённые операции старше 7 дней, все владельцы."""
    # partial/cancelled — те же терминальные статусы (op_status.py);
    # без них их строки не вычищались никогда.
    return await pool.fetchval(
        "WITH d AS (DELETE FROM operation_queue oq "
        "WHERE oq.status IN ('done','partial','failed','cancelled') "
        "AND oq.finished_at < now() - INTERVAL '7 days'"
        " AND NOT EXISTS (SELECT 1 FROM operation_queue r "
        "                  WHERE r.owner_id = oq.owner_id "
        f"                   AND r.status IN {op_status.sql_in_flight_list()} "
        "                    AND r.params ? 'retry_of_op' "
        "                    AND r.params->>'retry_of_op' = oq.id::text)"
        + BROADCAST_STOP_SOURCE_RETENTION_SQL
        + PENDING_OPERATION_RECEIPT_RETENTION_SQL
        + " RETURNING 1) SELECT COUNT(*) FROM d"
    ) or 0


async def clear_owner_completed_operations(pool: asyncpg.Pool, owner_id: int) -> int:
    """Очистка владельцем завершённых операций старше 24 часов из бота.

    Живой повтор опирается на журнал исходной операции (ON DELETE CASCADE),
    поэтому предок живого повтора не удаляется.
    """
    result = await pool.execute(
        "DELETE FROM operation_queue oq "
        "WHERE oq.owner_id=$1 AND oq.status IN ('done', 'partial', 'failed', 'cancelled') "
        "AND oq.finished_at < now() - interval '24 hours' "
        "AND NOT EXISTS (SELECT 1 FROM operation_queue r "
        "                 WHERE r.owner_id = oq.owner_id "
        f"                  AND r.status IN {op_status.sql_in_flight_list()} "
        "                   AND r.params->>'retry_of_op' = oq.id::text)"
        + BROADCAST_STOP_SOURCE_RETENTION_SQL + PENDING_OPERATION_RECEIPT_RETENTION_SQL,
        owner_id,
    )
    try:
        return int(str(result).split()[-1])
    except (ValueError, IndexError):
        return 0
