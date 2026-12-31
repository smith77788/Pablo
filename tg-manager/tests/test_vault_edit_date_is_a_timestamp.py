"""Правка business-сообщения сохраняется в архив, даже если оригинала там нет.

С 24.12.2026 в проде повторялось «vault: failed to admit/archive business edit»:
asyncpg.DataError — «invalid input for query argument $16: 1798160550 (expected a
datetime.date or datetime.datetime instance, got 'int')». В aiogram у Message поле
`date` — datetime, а `edit_date` — целое Unix-время; _msg_date отдавал его как есть,
и правка сообщения, пришедшего до подключения, терялась целиком.

Пул ниже кодирует параметр msg_date так же строго, как asyncpg для TIMESTAMPTZ.
"""
from __future__ import annotations

import datetime

from aiogram.types import Message

from services import vault_service as v

OWNER = 7_000_000_001
EDIT_TS = 1798160550  # то самое значение из журнала прода


def _edited_message() -> Message:
    # Апдейт edited_business_message в том виде, в каком его разбирает aiogram.
    return Message.model_validate({
        "message_id": 41,
        "date": 1798160000,
        "edit_date": EDIT_TS,
        "chat": {"id": 555, "type": "private", "first_name": "Боб", "username": "bob"},
        "from": {"id": 555, "is_bot": False, "first_name": "Боб"},
        "text": "исправленный текст",
        "business_connection_id": "conn-1",
    })


class _StrictPool:
    """Как asyncpg: в TIMESTAMPTZ годится только datetime, число — DataError."""

    def __init__(self):
        self.inserted: list[tuple] = []

    async def fetchrow(self, sql, *args):
        return None  # оригинала в архиве нет: пришёл до подключения

    async def execute(self, sql, *args):
        if "INSERT INTO vault_messages" in sql:
            msg_date = args[15]
            if msg_date is not None and not isinstance(msg_date, datetime.datetime):
                raise TypeError(
                    f"expected a datetime.date or datetime.datetime instance, "
                    f"got {type(msg_date).__name__!r}")
            self.inserted.append(args)
        return "OK"


def test_msg_date_turns_unix_edit_date_into_aware_datetime():
    got = v._msg_date(_edited_message())
    assert isinstance(got, datetime.datetime)
    assert got.tzinfo is not None
    assert got == datetime.datetime.fromtimestamp(EDIT_TS, tz=datetime.timezone.utc)


def test_msg_date_keeps_message_date_when_not_edited():
    msg = Message.model_validate({
        "message_id": 1, "date": 1798160000,
        "chat": {"id": 1, "type": "private", "first_name": "А"}, "text": "x"})
    got = v._msg_date(msg)
    assert isinstance(got, datetime.datetime)
    assert int(got.timestamp()) == 1798160000


async def test_edit_of_unarchived_message_is_saved(monkeypatch):
    monkeypatch.setattr(v, "encrypt_token", lambda t: "ENC:" + t)
    pool = _StrictPool()
    info = await v.record_edit(pool, _edited_message(), OWNER)
    assert info == {"changed": False}
    assert len(pool.inserted) == 1, "правка не попала в архив"
    assert pool.inserted[0][15] == datetime.datetime.fromtimestamp(
        EDIT_TS, tz=datetime.timezone.utc)
