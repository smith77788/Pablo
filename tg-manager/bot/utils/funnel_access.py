"""Доступ к воронке из кнопки бота.

`funnel_id` приходит из callback_data, а её собирает клиент: подделанной
кнопкой можно назвать чужую воронку. Обработчики воронок проверяют владение
здесь, через managed_bots.added_by.
"""
from __future__ import annotations

import logging

import asyncpg

from services.logger import log_exc_swallow

log = logging.getLogger(__name__)


async def _owns_funnel(pool: asyncpg.Pool, funnel_id: int, user_id: int) -> bool:
    try:
        return bool(
            await pool.fetchval(
                """SELECT 1 FROM funnels f
           JOIN managed_bots b ON b.bot_id = f.bot_id
           WHERE f.id=$1 AND b.added_by=$2""",
                funnel_id,
                user_id,
            )
        )
    except Exception:
        log_exc_swallow(log, "_owns_funnel fetchval failed")
        return False

