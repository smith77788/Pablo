"""CRM через @бот в любом чате (services/crm_inline): строки меню, нажатие клиента
под договорённостью и ссылки из меню (/start crmhelp, /start crm-<id>).

Строки собирает сервис (чистые данные), здесь — только типы Telegram.
Нажать «Верно / Не так» может любой участник чата, кроме владельца, один раз;
решение — у сервиса по токену черновика, а не по тексту кнопки.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime
from uuid import UUID

from aiogram import Bot, F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InlineQueryResultArticle,
    InputTextMessageContent, LinkPreviewOptions, Message,
)

from services import crm_inline

router = Router(name="inline_crm")
log = logging.getLogger(__name__)


def _button(b: dict, bot_username: str) -> InlineKeyboardButton:
    if b.get("callback"):
        return InlineKeyboardButton(text=b["text"], callback_data=b["callback"])
    if b.get("start"):
        return InlineKeyboardButton(text=b["text"], url=f"https://t.me/{bot_username}?start={b['start']}")
    return InlineKeyboardButton(text=b["text"], url=b["url"])


def to_result(a: dict, bot_username: str) -> InlineQueryResultArticle:
    rows = [[_button(b, bot_username) for b in row] for row in a.get("buttons") or []]
    return InlineQueryResultArticle(
        id=a["id"], title=a["title"], description=a["description"],
        input_message_content=InputTextMessageContent(
            message_text=a["text"], parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True)),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
    )


async def build_results(pool, uid: int, query: str, chat_type: str | None,
                        bot_username: str) -> list[InlineQueryResultArticle]:
    """Строки CRM для этого чата. Канал — ничего: договорённость там некому нажать."""
    if chat_type == "sender":
        arts = await crm_inline.self_results(pool, uid, query)
    elif chat_type in ("private", "group", "supergroup"):
        arts = await crm_inline.chat_results(pool, uid, query, datetime.now().date())
    else:
        arts = []
    return [to_result(a, bot_username) for a in arts]


@router.callback_query(F.data.startswith(crm_inline.CALLBACK_PREFIX))
async def on_pact_press(callback: CallbackQuery, bot: Bot, pool=None) -> None:
    data = (callback.data or "")[len(crm_inline.CALLBACK_PREFIX):]
    token, _, answer = data.rpartition(":")
    if not token or answer not in ("y", "n") or pool is None:
        await callback.answer()
        return
    u = callback.from_user
    res = await crm_inline.on_press(pool, token, answer == "y", {
        "id": u.id, "first_name": u.first_name, "last_name": u.last_name, "username": u.username})
    if res.get("alert"):
        await callback.answer(res["alert"], show_alert=True)
        return
    await callback.answer("Готово" if answer == "y" else "Передали продавцу")
    try:
        text = res.get("text") or ""
        if callback.inline_message_id:
            await bot.edit_message_text(text=text, inline_message_id=callback.inline_message_id,
                                        parse_mode="HTML", reply_markup=None)
        elif callback.message is not None:
            await callback.message.edit_text(text, parse_mode="HTML", reply_markup=None)
    except Exception:
        log.debug("inline_crm: сообщение не обновилось", exc_info=True)
    if res.get("owner_id") and res.get("owner_note"):
        try:
            # Сразу в мини-апп: карточка этого клиента, иначе — экран «Сегодня».
            await bot.send_message(int(res["owner_id"]), res["owner_note"],
                                   reply_markup=_exit_kb(res.get("contact_id")))
        except Exception:
            log.debug("inline_crm: владелец не получил уведомление", exc_info=True)


def _exit_kb(contact_id: str | None = None) -> InlineKeyboardMarkup:
    """Выход в мини-апп: карточка клиента или CRM → «Сегодня»; без мини-аппа — меню бота."""
    from bot.handlers.inline_workspace import app_button
    from bot.handlers.share_cards import BOT_USERNAME
    btn = (app_button("📇 Открыть в CRM", f"obj:contacts.{contact_id}") if contact_id
           else app_button("📱 Открыть CRM", "obj:crm.today"))
    if btn is None:
        btn = InlineKeyboardButton(text="🏠 Главное меню", url=f"https://t.me/{BOT_USERNAME}")
    return InlineKeyboardMarkup(inline_keyboard=[[btn]])


@router.message(CommandStart(deep_link=True, magic=F.args == crm_inline.HELP_START))
async def start_help(message: Message, bot: Bot) -> None:
    me = await bot.me()
    rows = [[InlineKeyboardButton(text="Попробовать в чате", switch_inline_query="")],
            *_exit_kb().inline_keyboard]
    await message.answer(crm_inline.HELP_TEXT.format(bot=me.username or ""), parse_mode="HTML",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(crm_inline.CARD_START)))
async def start_card(message: Message, command: CommandObject, pool=None) -> None:
    """Кнопка «Открыть карточку» из поиска: только свой контакт, только в личке."""
    if message.chat.type != "private" or pool is None:
        return
    raw = (command.args or "")[len(crm_inline.CARD_START):]
    try:
        cid = str(UUID(raw))
    except ValueError:
        await message.answer("Ссылка на карточку повреждена. Найдите клиента заново через @бот.",
                             reply_markup=_exit_kb())
        return
    name = await pool.fetchval(
        "SELECT COALESCE(NULLIF(display_name, ''), username, 'Клиент') FROM unified_contacts "
        "WHERE id = $1::uuid AND owner_id = $2", cid, message.from_user.id)
    if not name:
        await message.answer("Такого клиента в вашей CRM нет.", reply_markup=_exit_kb())
        return
    from bot.handlers.inline_workspace import app_button
    btn = app_button("📇 Открыть карточку", f"obj:contacts.{cid}")
    await message.answer(f"👤 {html.escape(str(name))}", parse_mode="HTML",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn]]) if btn else _exit_kb())


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(crm_inline.WORD_START)))
async def start_word(message: Message, command: CommandObject, pool=None) -> None:
    """«Проверить» под карточкой «Держу слово»: цифры из базы, кто бы ни нажал."""
    if pool is None:
        return
    text = await crm_inline.verify_word(pool, (command.args or "")[len(crm_inline.WORD_START):])
    await message.answer(text or "Ссылка устарела: попросите прислать карточку заново.", parse_mode="HTML",
                         reply_markup=_exit_kb())
