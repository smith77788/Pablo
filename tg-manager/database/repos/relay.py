"""Релей бота: ответ владельца клиенту «ответом на сообщение».

Вынесено из `database/db.py`; `db.find_session_by_forwarded_msg` реэкспортирует
это имя. Нужное из `db.py` берётся в момент вызова через `_db()`: `db.py`
импортирует этот файл при своей загрузке, и прямой импорт оборвался бы.
"""
from __future__ import annotations

import asyncpg


def _db():
    from database import db

    return db


async def find_session_by_forwarded_msg(
    pool: asyncpg.Pool, forwarded_msg_id: int, owner_id: int
) -> dict | None:
    """Релей-сессия, к которой относится пересланное владельцу сообщение.

    Номер сообщения уникален только внутри одного чата: у каждого владельца
    свой чат с главным ботом, и номера в них совпадают. Без владельца в
    условии ответ одного человека на своё сообщение №N уходил клиенту
    ДРУГОГО владельца, чьё пересланное сообщение имело тот же номер.
    """
    row = await pool.fetchrow(
        """SELECT rs.bot_id, rs.user_id, mb.token
           FROM relay_messages rm
           JOIN relay_sessions rs ON rs.id = rm.session_id
           JOIN managed_bots mb ON mb.bot_id = rs.bot_id
           WHERE rm.forwarded_msg_id=$1 AND mb.added_by=$2
           ORDER BY rm.id DESC LIMIT 1""",
        forwarded_msg_id,
        owner_id,
    )
    if row is None:
        return None
    return _db()._dec_bot_rows([row])[0]
