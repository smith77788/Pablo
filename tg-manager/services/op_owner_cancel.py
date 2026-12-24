"""Отмена операции владельцем из отчёта бота: ответ только по факту записи.

Вынесено из bot/handlers/botmother_menu.py (хендлер заморожен по размеру,
deploy/scripts/code_quality_gate.py). Между чтением статуса и записью
операция успевает стартовать или завершиться; дверь отмены
(operation_bus.cancel) тогда ничего не пишет и возвращает False, и бот не
должен говорить «отменена», раз отмены не было.
"""
from __future__ import annotations

import asyncpg

from bot.utils.op_names import status_label


async def cancel_owned_operation(pool: asyncpg.Pool, op_id: int, owner_id: int) -> str | None:
    """None — отмена подтверждена записью; иначе текст отказа для alert."""
    from services import operation_bus as _obus

    try:
        row = await pool.fetchrow(
            "SELECT id, status FROM operation_queue WHERE id=$1 AND owner_id=$2",
            op_id,
            owner_id,
        )
    except Exception:  # noqa: BLE001 — отказ показывается владельцу
        row = None
    if not row:
        return "Операция не найдена."
    if row["status"] not in tuple(_obus.CANCELLABLE):
        return f"Нельзя отменить операцию: она {status_label(row['status'])}"
    try:
        # Набор состояний в самом запросе двери, а не только в прочитанной
        # выше карточке: иначе поздняя запись переписала бы чужой итог.
        cancelled = await _obus.cancel(pool, op_id, owner_id)
    except Exception:  # noqa: BLE001 — отказ показывается владельцу
        return "⚠️ Не удалось отменить операцию. Попробуйте ещё раз через минуту."
    if not cancelled:
        return "Не удалось подтвердить отмену: состояние изменилось. Обновите отчёт."
    return None
