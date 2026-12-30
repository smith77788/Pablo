"""Склад ботов продвижения: запросы, которые нужны обоим интерфейсам.

Общий `db.warehouse_refresh_statuses` трогает весь склад платформы, и звать
его на каждом открытии экрана нельзя. Мини-апп из-за этого показывал
статусы, которые никто не обновлял: бот отстоял свои 21 день и всё равно
числился «⏳ Созревает», пока владелец не зайдёт в бота.
"""
from __future__ import annotations

import asyncpg


async def refresh_owner(pool: asyncpg.Pool, owner_id: int) -> int:
    """Перевести созревших ботов ОДНОГО владельца в статус «Готов».

    Возвращает, сколько ботов только что созрело.
    """
    result = await pool.execute(
        "UPDATE bot_warehouse SET status='ready', updated_at=NOW() "
        "WHERE owner_id=$1 AND status='aging' AND ready_at <= NOW()",
        int(owner_id),
    )
    try:
        return int(str(result).split()[-1])
    except Exception:
        return 0
