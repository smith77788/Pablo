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
    """Релей-сессия, к которой относится пересланное человеку сообщение.

    Номер сообщения уникален только внутри одного чата: у каждого человека
    свой чат с главным ботом, и номера в них совпадают. Поэтому ищем по паре
    (номер, получатель). Без этого ответ одного человека на своё сообщение №N
    уходил клиенту ДРУГОГО владельца, чьё пересланное сообщение имело тот же
    номер. Старые строки без получателя принадлежат владельцу бота.
    `owner_id` — тот, кто отвечает: владелец или человек из его команды.
    """
    row = await pool.fetchrow(
        """SELECT rs.bot_id, rs.user_id, mb.token
           FROM relay_messages rm
           JOIN relay_sessions rs ON rs.id = rm.session_id
           JOIN managed_bots mb ON mb.bot_id = rs.bot_id
           WHERE rm.forwarded_msg_id=$1
             AND (rm.recipient_id=$2
                  OR (rm.recipient_id IS NULL AND mb.added_by=$2))
           ORDER BY rm.id DESC LIMIT 1""",
        forwarded_msg_id,
        owner_id,
    )
    if row is None:
        return None
    return _db()._dec_bot_rows([row])[0]


async def save_forwarded(
    pool: asyncpg.Pool, session_id: int, text: str,
    forwarded_msg_id: int | None, recipient_id: int,
) -> None:
    """Входящее сообщение клиента, пересланное конкретному человеку."""
    await pool.execute(
        "INSERT INTO relay_messages(session_id, direction, text, forwarded_msg_id,"
        " recipient_id) VALUES($1, 'in', $2, $3, $4)",
        session_id, text, forwarded_msg_id, recipient_id,
    )
