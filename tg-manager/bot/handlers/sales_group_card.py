"""Живая карточка «Вместе дешевле» в любом чате (services/sales_group).

Участник приходит от бота продавца по ссылке /start gs-<приглашение>, выбирает
чат, и карточка с ценой уходит туда от его имени. Дальше бот сам правит её при
каждом новом участнике. Адрес сообщения Telegram даёт при выборе строки (если у
бота включён inline feedback) или при первом нажатии «Обновить цену».
"""
from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery, ChosenInlineResult, InlineKeyboardButton, InlineKeyboardMarkup, InlineQueryResultArticle,
    Message, SwitchInlineQueryChosenChat,
)

from services import sales_group

router = Router(name="sales_group_card")
log = logging.getLogger(__name__)


async def results(pool, query: str, bot_username: str) -> list[InlineQueryResultArticle]:
    from bot.handlers.inline_crm import to_result
    try:
        card = await sales_group.inline_article(pool, query)
    except Exception:
        log.warning("sales_group_card: карточка не собрана", exc_info=True)
        card = None
    return [to_result(card, bot_username)] if card else []


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(sales_group.SHARE_START)))
async def start_share(message: Message, command: CommandObject, pool=None) -> None:
    """«Живая карточка в чат»: одна кнопка — и выбор чата."""
    ref = sales_group.parse_ref((command.args or "")[len(sales_group.SHARE_START):])
    g = await sales_group.by_token(pool, ref[0]) if ref and pool is not None else None
    if not g or g["status"] != "open":
        await message.answer("Эта компания уже закрыта. Соберите новую у продавца.")
        return
    query = f"{sales_group.INLINE_PREFIX}{ref[0]}-{ref[1]}"
    await message.answer(
        sales_group.card_text(g) + "\n\nВыберите чат: цена на карточке будет падать прямо там.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💬 Выбрать чат", switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
                query=query, allow_user_chats=True, allow_group_chats=True, allow_channel_chats=True))],
            [InlineKeyboardButton(text="↩️ Вернуться к продавцу", url=f"https://t.me/{g['bot_username']}")]]))


@router.chosen_inline_result(F.result_id.startswith(sales_group.INLINE_PREFIX))
async def on_sent(chosen: ChosenInlineResult, pool=None) -> None:
    ref = sales_group.parse_ref(chosen.result_id[len(sales_group.INLINE_PREFIX):])
    g = await sales_group.by_token(pool, ref[0]) if ref and pool is not None else None
    if g and chosen.inline_message_id:
        await sales_group.remember_card(pool, g["id"], chosen.inline_message_id)


@router.callback_query(F.data.startswith(sales_group.CARD_CALLBACK))
async def on_refresh(callback: CallbackQuery, bot: Bot, pool=None) -> None:
    ref = sales_group.parse_ref((callback.data or "")[len(sales_group.CARD_CALLBACK):])
    g = await sales_group.by_token(pool, ref[0]) if ref and pool is not None else None
    if not g:
        await callback.answer("Компания не найдена")
        return
    price = sales_group._money(sales_group.group_price(g), g["currency"])
    await callback.answer(f"Нас {sales_group.people(g['members'])}, цена {price}")
    if not callback.inline_message_id:
        return
    if g["status"] == "open":
        await sales_group.remember_card(pool, g["id"], callback.inline_message_id)
    try:
        await bot.edit_message_text(
            text=sales_group.card_text(g), inline_message_id=callback.inline_message_id, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup.model_validate(
                {"inline_keyboard": sales_group.telegram_rows(sales_group.live_buttons(g, ref[1]))}))
    except Exception:
        # Цена не изменилась — Telegram отвечает «message is not modified».
        log.debug("sales_group_card: карточка не изменилась", exc_info=True)
