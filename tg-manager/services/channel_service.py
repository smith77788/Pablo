"""Channel service — вспомогательные функции для статистики каналов.
Подключён: `mini_app_api.channel_detail` берёт отсюда posts_published
(публикаций через нас) для карточки канала (экран s-chdetail).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

import asyncpg

log = logging.getLogger(__name__)


async def get_channel_stats(
    pool: asyncpg.Pool,
    channel_id: int,
    owner_id: int,
) -> dict:
    """Возвращает статистику канала из БД.

    Поля результата:
        members       — последнее известное кол-во участников (int | None)
        posts_published — записи успешных публикаций в журнале (int | None)
        joined_at     — дата добавления канала в систему (datetime | None)
        title         — название канала (str | None)
        username      — @username канала (str | None)
    """
    # Базовые данные из managed_channels
    row = await pool.fetchrow(
        "SELECT title, username, added_at FROM managed_channels "
        "WHERE owner_id=$1 AND channel_id=$2",
        owner_id,
        channel_id,
    )

    title: Optional[str] = None
    username: Optional[str] = None
    joined_at: Optional[datetime] = None

    if row:
        title = row["title"]
        username = row["username"]
        joined_at = row["added_at"]

    # Только типы, для которых успешная строка журнала относится к публикации
    # и target содержит точный Telegram channel_id; это не счётчик всех постов.
    posts_published: Optional[int] = None
    if not row:
        return {"members": None, "posts_published": None, "joined_at": None,
                "title": None, "username": None}
    try:
        count_row = await pool.fetchrow(
            "SELECT COUNT(*) AS cnt FROM operation_log ol "
            "JOIN operation_queue oq ON oq.id = ol.op_id "
            "WHERE oq.owner_id=$1 AND ol.target=$2 AND ol.status='ok' "
            "AND oq.op_type IN ('mass_publish', 'quick_post', 'bulk_post_chans')",
            owner_id,
            str(channel_id),
        )
        count = count_row["cnt"] if count_row else None
        if type(count) is int and count >= 0:
            posts_published = count
    except Exception:
        log.warning("get_channel_stats: publication journal unavailable")

    return {
        "members": None,  # берётся из Telethon при необходимости
        "posts_published": posts_published,
        "joined_at": joined_at,
        "title": title,
        "username": username,
    }
