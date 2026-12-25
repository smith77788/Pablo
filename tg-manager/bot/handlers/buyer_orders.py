"""Все заказы покупателя у продавцов сети: /myorders и ссылка ?start=orders."""
from __future__ import annotations

import asyncpg
from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from services import buyer_orders as bo

router = Router()


async def _show(message: Message, pool: asyncpg.Pool) -> None:
    rows = await bo.list_for(pool, message.from_user.id)
    await message.answer(bo.render(rows), parse_mode="HTML")


@router.message(Command("myorders"))
async def cmd_orders(message: Message, pool: asyncpg.Pool) -> None:
    await _show(message, pool)


@router.message(CommandStart(deep_link=True, magic=F.args == "orders"))
async def start_orders(message: Message, pool: asyncpg.Pool) -> None:
    await _show(message, pool)
