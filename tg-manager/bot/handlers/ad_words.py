"""Реклама из слов покупателей: /adwords — объявления из настоящих фраз.

Сбор и метки — services/ad_words.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import ad_words as aw

log = logging.getLogger(__name__)
router = Router(name="ad_words")


@router.message(Command("adwords"), F.chat.type == "private")
async def cmd_adwords(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    owner_id = int(message.from_user.id)
    try:
        items = await aw.variants(pool, owner_id)
        if items:
            await aw.open_doors(pool, owner_id, items)
    except Exception:
        log.warning("ad_words: объявления не собрались", exc_info=True)
        await message.answer("Объявления сейчас не собрались. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    has_link = any(item.get("link") for item in items)
    await message.answer(aw.screen_text(items, has_link), parse_mode="HTML",
                         reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "adwords"),
                F.chat.type == "private")
async def start_adwords(message: Message, pool=None) -> None:
    await cmd_adwords(message, pool)
