"""Вердикт по источнику: /verdict — доливать, подождать или остановить.

Расчёт и пороги значимости — services/source_verdict.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import source_verdict as sv

log = logging.getLogger(__name__)
router = Router(name="source_verdict")


@router.message(Command("verdict"), F.chat.type == "private")
async def cmd_verdict(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите бота: /bots",
                             reply_markup=terminal_kb())
        return
    try:
        rows = await sv.report(pool, int(message.from_user.id))
    except Exception:
        log.warning("source_verdict: вердикты не собрались", exc_info=True)
        await message.answer("Вердикты сейчас не собрались. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(sv.report_text(rows), parse_mode="HTML",
                         reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "verdict"),
                F.chat.type == "private")
async def start_verdict(message: Message, pool=None) -> None:
    await cmd_verdict(message, pool)
