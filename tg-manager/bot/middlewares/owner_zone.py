"""Пояс владельца на время апдейта: время в сообщениях бота — по его часам.

Бот показывал время из базы в UTC без пометки, а мини-апп — в поясе владельца
(Настройки → Часовой пояс, или пояс устройства). Здесь пояс читается один раз
на апдейт личного чата и кладётся в services/owner_time, откуда его берёт
owner_time.when(dt). Сбой чтения — пояс продукта, апдейт не страдает.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from services import owner_time


class OwnerZoneMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        pool = data.get("pool")
        if user is None or pool is None:
            return await handler(event, data)
        token = owner_time.set_zone(await owner_time.owner_zone(pool, int(user.id)))
        try:
            return await handler(event, data)
        finally:
            owner_time.reset_zone(token)
