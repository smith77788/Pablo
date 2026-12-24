"""Only native Telegram join/leave notices. No guessed IDs or message text."""
from __future__ import annotations

import asyncio
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter

log = logging.getLogger(__name__)
KINDS = frozenset({"new_chat_members", "left_chat_member"})
WINDOW = timedelta(hours=48)
LIMIT = 25


@dataclass(frozen=True)
class Notice:
    message_id: int
    sent_at: datetime


def notice_from(message, chat_id: int, *, now: datetime | None = None) -> Notice | None:
    # Service content type is provided by Telegram, not inferred from text.
    if (message is None or getattr(getattr(message, "chat", None), "id", None) != chat_id
            or getattr(message, "content_type", None) not in KINDS):
        return None
    mid = getattr(message, "message_id", None)
    date = getattr(message, "date", None)
    cutoff = now or datetime.now(UTC)
    if type(mid) is not int or mid <= 0 or not isinstance(date, datetime) or date.tzinfo is None:
        return None
    return Notice(mid, date) if cutoff - WINDOW < date <= cutoff else None


async def remember(pool, chat_id: int, notice: Notice) -> None:
    # Prune only the small index; never touch actual Telegram messages here.
    await pool.execute(
        """WITH expired AS (
             SELECT chat_id, message_id FROM guard_service_messages
             WHERE sent_at <= NOW() - INTERVAL '48 hours' ORDER BY sent_at LIMIT 200
           ), purged AS (
             DELETE FROM guard_service_messages t USING expired e
             WHERE (t.chat_id, t.message_id) = (e.chat_id, e.message_id)
           )
           INSERT INTO guard_service_messages(chat_id, message_id, sent_at)
           VALUES ($1,$2,$3) ON CONFLICT (chat_id,message_id) DO NOTHING""",
        chat_id, notice.message_id, notice.sent_at,
    )


async def candidates(pool, chat_id: int) -> tuple[tuple[Notice, ...], bool]:
    rows = await pool.fetch(
        """SELECT message_id, sent_at FROM guard_service_messages
           WHERE chat_id=$1 AND sent_at > NOW() - INTERVAL '48 hours' AND sent_at <= NOW()
           ORDER BY sent_at DESC, message_id DESC LIMIT $2""", chat_id, LIMIT + 1)
    return tuple(Notice(r["message_id"], r["sent_at"]) for r in rows[:LIMIT]), len(rows) > LIMIT


@dataclass(frozen=True)
class Preview:
    chat_id: int
    owner: int
    notices: tuple[Notice, ...]
    expires: float


_previews: dict[str, Preview] = {}


def offer(chat_id: int, owner: int, notices: tuple[Notice, ...]) -> str:
    now = monotonic()
    for key, item in list(_previews.items()):
        if item.expires <= now or (item.chat_id, item.owner) == (chat_id, owner):
            _previews.pop(key)
    if len(_previews) >= 512:
        _previews.pop(next(iter(_previews)))
    key = secrets.token_urlsafe(16)
    _previews[key] = Preview(chat_id, owner, notices, now + 90)
    return key


def take(token: str, chat_id: int, owner: int) -> Preview | None:
    item = _previews.get(token)
    if not item or item.expires <= monotonic() or (item.chat_id, item.owner) != (chat_id, owner):
        return None
    return _previews.pop(token)


async def apply(bot, pool, preview: Preview) -> tuple[int, int]:
    """Count only confirmed deletions. Stop after a limit or ambiguous response."""
    deleted: list[int] = []
    for item in preview.notices:
        now = datetime.now(UTC)
        if not now - WINDOW < item.sent_at <= now:
            continue
        try:
            ok = await asyncio.wait_for(bot.delete_message(preview.chat_id, item.message_id), timeout=4)
        except TelegramRetryAfter:
            break
        except TelegramBadRequest:
            continue
        except Exception:
            break
        if ok is not True:
            break
        deleted.append(item.message_id)
    if deleted:
        try:
            await pool.execute(
                "DELETE FROM guard_service_messages WHERE chat_id=$1 AND message_id=ANY($2::bigint[])",
                preview.chat_id, deleted,
            )
        except Exception:
            # Telegram already confirmed the deletions: a DB error cannot undo them.
            log.warning("Не сохранены результаты очистки системных уведомлений")
    return len(deleted), len(preview.notices) - len(deleted)
