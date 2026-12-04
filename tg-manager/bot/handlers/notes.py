"""Bot notes handler."""

from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
import asyncpg
from bot.callbacks import NoteCb
from bot.keyboards import back_to_bot
from database import db
from bot.utils.op_helpers import cancel_kb, safe_answer, terminal_kb

router = Router()

_MAX_BOT_NOTE = 2000


class EditNote(StatesGroup):
    waiting_text = State()


@router.callback_query(NoteCb.filter(F.action == "edit"))
async def cb_note_edit(
    callback: CallbackQuery,
    callback_data: NoteCb,
    pool: asyncpg.Pool,
    state: FSMContext,
) -> None:

    chat = getattr(callback.message, "chat", None)
    if chat is None or chat.type != "private" or chat.id != callback.from_user.id:
        await callback.answer("Заметку можно редактировать только в личке с ботом.", show_alert=True)
        return
    row = await db.get_owned_bot_note(pool, callback_data.bot_id, callback.from_user.id)
    if not row:
        await callback.answer("Бот не найден.", show_alert=True)
        return
    await safe_answer(callback)
    raw_note = row.get("note") or "(нет заметки)"
    if len(raw_note) > 500:
        raw_note = raw_note[:500] + "…"
    current = raw_note.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    await state.set_state(EditNote.waiting_text)
    await state.update_data(bot_id=callback_data.bot_id)
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.callbacks import BotCb

    _kb = InlineKeyboardBuilder()
    _kb.button(
        text="❌ Отмена",
        callback_data=BotCb(action="select", bot_id=callback_data.bot_id),
    )
    _kb.adjust(1)
    await callback.message.edit_text(
        f"📝 <b>Заметка к боту</b>\n\nТекущая: <i>{current}</i>\n\n"
        "📌 <b>Что это?</b>\n"
        "Заметка — личная пометка для бота, видна только вам. Помогает не запутаться среди нескольких ботов.\n\n"
        "💡 <b>Как использовать:</b>\n"
        "• Запишите назначение бота (например: «продажи», «тест»)\n"
        "• Отправьте «-» чтобы удалить заметку\n\n"
        "Отправьте новый текст заметки:",
        parse_mode="HTML",
        reply_markup=_kb.as_markup(),
    )


@router.message(EditNote.waiting_text, F.text)
async def msg_note_text(
    message: Message, state: FSMContext, pool: asyncpg.Pool
) -> None:
    if message.chat.type != "private" or message.chat.id != message.from_user.id:
        return  # Do not echo a private note or its editor in a public chat.
    data = await state.get_data()
    bot_id = data.get("bot_id")
    if not isinstance(bot_id, int) or isinstance(bot_id, bool) or bot_id <= 0:
        await state.clear()
        await message.answer("Редактор устарел. Откройте заметку заново.", reply_markup=terminal_kb())
        return
    text = message.text.strip()
    note = "" if text == "-" else text
    if len(note) > _MAX_BOT_NOTE:
        await message.answer("Заметка слишком длинная. Введите не более 2000 символов.", reply_markup=cancel_kb())
        return
    saved = await db.save_bot_note(pool, bot_id, message.from_user.id, note)
    await state.clear()
    if not saved:
        await message.answer("Заметка не сохранена: бот удалён или больше вам недоступен.", reply_markup=terminal_kb())
        return
    await message.answer(
        "✅ Заметка сохранена." if note else "🗑 Заметка удалена.",
        reply_markup=back_to_bot(bot_id),
    )
