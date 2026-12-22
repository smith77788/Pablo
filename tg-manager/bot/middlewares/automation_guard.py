"""Кнопки «Автоматизация» работают только с ботом нажавшего.

bot_id приходит из callback_data, а её собирает клиент. Список правил,
включение, выключение и удаление (bot/handlers/crm.py) брали bot_id из кнопки
как есть: кнопкой `au:toggle:<чужой бот>:<правило>` можно было выключить или
удалить чужое правило и прочитать чужой список. Доступ — тот же, что у
карточки бота (`db.get_bot`): свой бот, бот экосистемы или рабочего
пространства. Ставится на роутер crm в main.py.
"""
from __future__ import annotations

import logging

from aiogram import BaseMiddleware

from bot.callbacks import AutoCb
from database import db

log = logging.getLogger(__name__)

_PREFIX = "au:"


class AutomationBotGuard(BaseMiddleware):
    async def __call__(self, handler, event, data):
        raw = getattr(event, "data", None) or ""
        if not raw.startswith(_PREFIX):
            return await handler(event, data)
        try:
            bot_id = AutoCb.unpack(raw).bot_id
        except (TypeError, ValueError):
            bot_id = 0
        pool = data.get("pool")
        user = getattr(event, "from_user", None)
        allowed = False
        if bot_id and pool is not None and user is not None:
            try:
                allowed = await db.get_bot(pool, bot_id, user.id) is not None
            except Exception:
                log.warning("automation guard: проверка бота %s не удалась", bot_id,
                            exc_info=True)
        if not allowed:
            await event.answer("Бот не найден", show_alert=True)
            return None
        return await handler(event, data)
