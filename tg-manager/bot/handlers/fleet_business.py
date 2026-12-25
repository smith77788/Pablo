"""Бизнес-сообщения аккаунтов флота — менеджеру продаж аккаунта.

Бот Infragram подключён к аккаунтам флота как «чат-бот» Telegram Business
(services/account_business_bot): личка аккаунта приходит главному боту
апдейтом business_message. Хранилище (bot/handlers/business_vault) такие
подключения не принимает — это не его владелец, — и раньше сообщения клиентов
аккаунта на этом и терялись: до менеджера продаж они не доходили (23.12.2026).

Роутер стоит в main.py ПЕРЕД Хранилищем. Подключение флота забирает
services/account_sales.on_business_message; любое другое уходит дальше
(SkipHandler), к Хранилищу, как раньше. Сообщения от других аккаунтов флота
того же владельца бот принимает и не отвечает (services/business_bot_watch).
"""
from __future__ import annotations

import logging

import asyncpg
from aiogram import Bot, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.types import Message

router = Router(name="fleet_business")


@router.business_message()
async def on_fleet_business_message(message: Message, bot: Bot, pool: asyncpg.Pool) -> None:
    from services import account_sales, business_bot_watch

    sender = getattr(message, "from_user", None)
    try:
        # Другой аккаунт флота того же владельца — не клиент: менеджер молчит.
        if sender and await business_bot_watch.is_fleet_peer(
                pool, message.business_connection_id, sender.id):
            return
    except Exception:  # проверка не должна мешать ответу клиенту
        logging.getLogger(__name__).debug("fleet_business: проверка своих не прошла",
                                          exc_info=True)
    if not await account_sales.on_business_message(pool, bot, message):
        raise SkipHandler()
