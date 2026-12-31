"""Утренний голос владельца: /morning — спросил голосом, получил цифры.

Понимание вопроса, цифры и единственная просьба — services/owner_voice.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.types import BufferedInputFile, Message

from bot.utils.op_helpers import terminal_kb
from services import owner_voice as ov

log = logging.getLogger(__name__)
router = Router(name="owner_voice")

NO_VOICE = "\n\nПриватная озвучка сейчас недоступна, поэтому ответ текстом."


@router.message(Command("morning"), F.chat.type == "private")
async def cmd_morning(message: Message, pool=None, command=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    owner_id = int(message.from_user.id)
    said = " ".join(str(getattr(command, "args", "") or "").lower().split())
    try:
        if said in ("on", "вкл", "включить"):
            await ov.switch(pool, owner_id, True)
        elif said in ("off", "выкл", "выключить"):
            await ov.switch(pool, owner_id, False)
        on = await ov.enabled(pool, owner_id)
    except Exception:
        log.warning("owner_voice: экран не собрался", exc_info=True)
        await message.answer("Сейчас не получилось. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(ov.screen_text(on), parse_mode="HTML", reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "morning"),
                F.chat.type == "private")
async def start_morning(message: Message, pool=None) -> None:
    await cmd_morning(message, pool)


# StateFilter(None): идущий диалог (например, цена на полке) голосовое не отдаёт.
@router.message(F.voice, StateFilter(None), F.chat.type == "private")
async def heard_owner(message: Message, pool=None) -> None:
    """Голосовое владельца — только при включённом утреннем голосе."""
    # Выключено — апдейт идёт дальше (SkipHandler), а не пропадает здесь.
    if pool is None or not await ov.enabled(pool, int(message.from_user.id)):
        raise SkipHandler
    from services.sales_senses import SPEECH_FAILED, SPEECH_UNAVAILABLE, speech_ready
    owner_id = int(message.from_user.id)
    voice = message.voice
    if not speech_ready():
        await message.answer(SPEECH_UNAVAILABLE + " Спросите текстом.", reply_markup=terminal_kb())
        return
    if int(getattr(voice, "duration", 0) or 0) > ov.VOICE_MAX_SEC:
        await message.answer(f"Голосовое длиннее {ov.VOICE_MAX_SEC} секунд: спросите короче "
                             "или текстом.", reply_markup=terminal_kb())
        return
    said = await ov.hear_owner(owner_id, voice.file_id,
                               int(getattr(voice, "file_size", 0) or 0),
                               int(getattr(voice, "duration", 0) or 0))
    if not said:
        await message.answer(SPEECH_FAILED + " Спросите ещё раз или текстом.",
                             reply_markup=terminal_kb())
        return
    topic = ov.topic_of(said)
    if not topic:
        await message.answer(ov.dont_understand(), reply_markup=terminal_kb())
        return
    try:
        data = await ov.numbers(pool, owner_id, topic)
    except Exception:
        log.warning("owner_voice: цифры не собрались", exc_info=True)
        await message.answer("Цифры сейчас не собрались. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    text = ov.answer_text(topic, data)
    spoken = await ov.voice_bytes(owner_id, text)
    if spoken:
        await message.answer_voice(BufferedInputFile(spoken[0], filename="morning.mp3"),
                                   caption=text[:900], reply_markup=terminal_kb())
        return
    await message.answer(text + NO_VOICE, reply_markup=terminal_kb())
