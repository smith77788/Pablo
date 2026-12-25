"""Публикация в канал, который ведёт сам бот, без аккаунта (mass_publish с via_bot).

Доступ и чтение канала — services/va_bot_door.py. Здесь только исполнение: пост
выходит один раз, а его исход пишется в журнал операции.
"""
from __future__ import annotations

from services import outcome_codes as _outcomes

async def _bot_refusal(bot, owner_id: int, chat_id: int) -> str:
    """Почему публиковать сейчас нельзя; пусто — можно."""
    member = await bot.get_chat_member(chat_id, owner_id)
    status = getattr(member.status, "value", member.status)
    if status == "creator" or (status == "administrator" and getattr(member, "can_post_messages", False)):
        return ""
    return "Вы больше не администратор этого канала с правом публиковать"


async def _deliver_by_bot(pool, bot, op_id: int, owner_id: int, channel_id: int, text: str, *,
                  photo: bytes | None = None, pillar: str | None = None) -> dict:
    """Опубликовать пост ботом — исход операции mass_publish с via_bot."""
    from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
    from aiogram.types import BufferedInputFile

    from services import content_memory, va_media
    from services.va_bot_door import chat_id_of, disconnect, ready

    chat_id, target = chat_id_of(channel_id), str(int(channel_id))
    if target in await _w.completed_targets(pool, op_id):
        return _bot_done(1)       # пост вышел на прошлом прогоне, второй раз не публикуем
    if await _w._is_cancelled(pool, op_id):
        return {"status": "cancelled", "ok": 0, "failed": 0, "summary": "Отменено"}
    error, msg = "", None
    if not await ready(pool, owner_id, channel_id):
        error = "Бот больше не администратор канала. Добавьте его снова, и публикации продолжатся"
    try:
        error = error or await _bot_refusal(bot, owner_id, chat_id)
        if not error:
            if photo and va_media.caption_fits(text):
                msg = await bot.send_photo(chat_id, BufferedInputFile(photo, "post.jpg"),
                                           caption=text, parse_mode="HTML")
            else:
                msg = await bot.send_message(chat_id, text, parse_mode="HTML")
    except TelegramRetryAfter as e:
        return {"status": "requeue", "defer_s": int(e.retry_after) + 5, "ok": 0, "failed": 0,
                "reason": "Telegram попросил подождать, публикация продолжится автоматически"}
    except TelegramForbiddenError:
        await disconnect(pool, chat_id)
        error = "Бот больше не администратор канала. Добавьте его снова, и публикации продолжатся"
    except TelegramNetworkError:
        # Пост мог успеть выйти: повтор вслепую дал бы второй такой же.
        error = "Связь с Telegram прервалась, и неизвестно, вышел ли пост. Проверьте канал"
    except Exception as e:
        _w.log.warning("bot_channel: публикация op=%s не прошла: %s", op_id, e)
        error = f"Telegram не принял пост: {str(e)[:150]}"
    await _w._journal_write(
        pool, "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
              "VALUES($1,1,$2,$3,$4,$5)",
        op_id, target, "error" if error else "ok", error or "Опубликовал бот",
        _outcomes.classify_message(error) if error else _outcomes.OK,
        log_ctx=f" [bot_channel op={op_id}]")
    await pool.execute("UPDATE operation_queue SET total_items=1, done_items=1 WHERE id=$1", op_id)
    if error:
        return {"status": "done", "ok": 0, "failed": 1, "summary": error}
    await content_memory.record_published(pool, owner_id, target, text, op_id=op_id, pillar=pillar,
                                          msg_id=msg.message_id)
    await pool.execute("UPDATE managed_channels SET last_post_at=now() WHERE owner_id=$1 AND channel_id=$2",
                       int(owner_id), int(channel_id))
    return _bot_done(1)


def _bot_done(ok: int) -> dict:
    return {"status": "done", "ok": ok, "failed": 0, "summary": f"Опубликовано: {ok}, ошибок: 0"}


from services import op_worker as _w  # noqa: E402  (в конце: циклический импорт)
