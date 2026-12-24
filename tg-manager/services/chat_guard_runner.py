"""Фоновый сметатель капчи «Модератора чатов».

Новичок, не нажавший «Я не бот» до дедлайна, должен быть удалён из чата. Кнопку
он может проигнорировать (или это реально бот), поэтому наказание применяем НЕ по
клику, а по времени — этим фоновым циклом. Записи персистентны, так что кара
догоняет нарушителя даже после рестарта бота.
"""
from __future__ import annotations

import asyncio
import logging
import time

import asyncpg

from services import chat_guard as cg
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)

_POLL_INTERVAL_S = 15.0
# Паузы перед попытками разбана после исключения (первая — как раньше).
_UNBAN_PAUSES_S = (0.4, 2.0, 5.0)


async def _punish_expired(pool: asyncpg.Pool, bot, row: dict) -> None:
    """Наказать не прошедшего капчу: удалить сообщение-капчу + кик/бан."""
    chat_id = int(row["chat_id"])
    uid = int(row["user_id"])
    action = row.get("action") or "kick"
    # Убрать сообщение с кнопкой (оно больше не нужно).
    try:
        if row.get("captcha_msg_id"):
            await bot.delete_message(chat_id, int(row["captcha_msg_id"]))
    except Exception:
        log_exc_swallow(log, "guard_runner: delete captcha msg")
    # Наказание.
    try:
        await bot.ban_chat_member(chat_id, uid)
    except Exception:
        log_exc_swallow(log, "guard_runner: punish")
        return
    if action != "ban":
        # kick — бан+разбан, чтобы человек мог вернуться и пройти капчу заново.
        # Разбан повторяем: раньше он шёл в одном try с баном, и сбой связи
        # ровно на разбане молча превращал «исключить» в вечный бан —
        # человек, просто не успевший нажать кнопку, больше не мог войти.
        for attempt, pause in enumerate(_UNBAN_PAUSES_S):
            await asyncio.sleep(pause)
            try:
                await bot.unban_chat_member(chat_id, uid, only_if_banned=True)
                break
            except Exception:
                if attempt == len(_UNBAN_PAUSES_S) - 1:
                    log.error(
                        "chat_guard_runner: не снят бан после исключения chat=%s "
                        "user=%s — человек не сможет вернуться, пока его не "
                        "разбанят вручную", chat_id, uid, exc_info=True)
    log.info("chat_guard_runner: капча не пройдена chat=%s user=%s → %s",
             chat_id, uid, action)


async def sweep_once(pool: asyncpg.Pool, bot, limit: int = 50) -> int:
    """Один проход: наказать всех просроченных. Возвращает число обработанных."""
    try:
        expired = await cg.captcha_pop_expired(pool, limit=limit)
    except Exception:
        log.exception("chat_guard_runner: не смог выбрать просроченные капчи")
        return 0
    from services import join_check
    for row in expired:
        # Проверка заявки в личке — человек ещё не в чате: отклонить заявку, а не кикать.
        if row.get("action") in (join_check.ACTION_JOIN, join_check.ACTION_PASSED):
            await join_check.expire(bot, row)
        else:
            await _punish_expired(pool, bot, row)
    return len(expired)


async def run(pool: asyncpg.Pool, bot) -> None:
    """Фоновый цикл: каждые ~15 сек кикает не прошедших капчу к дедлайну."""
    log.info("chat_guard_runner: старт цикла капчи")
    while True:
        try:
            await sweep_once(pool, bot)
        except Exception:
            log.exception("chat_guard_runner: цикл упал, продолжаем")
        await asyncio.sleep(_POLL_INTERVAL_S)
