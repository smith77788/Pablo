"""Живые карточки продавца в любом чате: компания и товар.

Покупатель приходит от бота продавца по ссылке /start gs-… (компания,
services/sales_group) или ps-… (товар, services/sales_showcase), выбирает чат, и
карточка уходит туда от его имени. Дальше бот сам правит на ней цену. Адрес
сообщения Telegram даёт при выборе строки (если у бота включён inline feedback)
или при первом нажатии кнопки «Обновить».
"""
from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery, ChosenInlineResult, InlineKeyboardButton, InlineKeyboardMarkup, InlineQueryResultArticle,
    Message, SwitchInlineQueryChosenChat,
)

from services import sales_group, sales_showcase

router = Router(name="sales_group_card")
log = logging.getLogger(__name__)


async def results(pool, query: str, bot_username: str) -> list[InlineQueryResultArticle]:
    from bot.handlers.inline_crm import to_result
    mod = sales_group if query.startswith(sales_group.INLINE_PREFIX) else sales_showcase
    try:
        card = await mod.inline_article(pool, query)
    except Exception:
        log.warning("sales_group_card: карточка не собрана", exc_info=True)
        card = None
    return [to_result(card, bot_username)] if card else []


async def _group(pool, raw: str) -> tuple[dict | None, tuple]:
    ref = sales_group.parse_ref(raw)
    return (await sales_group.by_token(pool, ref[0]) if ref and pool is not None else None), ref or ()


async def _product(pool, raw: str) -> tuple[dict | None, tuple]:
    ref = sales_showcase.parse_ref(raw)
    return (await sales_showcase.product(pool, ref[0]) if ref and pool is not None else None), ref or ()


async def _choose_chat(message: Message, text: str, query: str, shop: str) -> None:
    await message.answer(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Выбрать чат", switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
            query=query, allow_user_chats=True, allow_group_chats=True, allow_channel_chats=True))],
        [InlineKeyboardButton(text="↩️ Вернуться к продавцу", url=f"https://t.me/{shop}")]]))


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(sales_group.SHARE_START)))
async def start_share(message: Message, command: CommandObject, pool=None) -> None:
    """«Живая карточка в чат»: одна кнопка — и выбор чата."""
    g, ref = await _group(pool, (command.args or "")[len(sales_group.SHARE_START):])
    if not g or g["status"] != "open":
        await message.answer("Эта компания уже закрыта. Соберите новую у продавца.")
        return
    await _choose_chat(message, sales_group.card_text(g) + "\n\nВыберите чат: цена на карточке будет падать прямо там.",
                       f"{sales_group.INLINE_PREFIX}{ref[0]}-{ref[1]}", g["bot_username"])


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(sales_showcase.SHARE_START)))
async def start_share_product(message: Message, command: CommandObject, pool=None) -> None:
    p, ref = await _product(pool, (command.args or "")[len(sales_showcase.SHARE_START):])
    if not p or not p["on_sale"]:
        await message.answer("Этот товар сейчас не продаётся.")
        return
    # Пришедшие по карточке записываются за тем, кто её отправил, а не за тем,
    # чей номер стоит в ссылке.
    await _choose_chat(message, sales_showcase.card_text(p) + "\n\nВыберите чат: цена на карточке обновляется сама.",
                       f"{sales_showcase.INLINE_PREFIX}{p['id']}-{message.from_user.id}", p["bot_username"])


@router.chosen_inline_result(F.result_id.startswith(sales_group.INLINE_PREFIX))
async def on_sent(chosen: ChosenInlineResult, pool=None) -> None:
    g, _ = await _group(pool, chosen.result_id[len(sales_group.INLINE_PREFIX):])
    if g and chosen.inline_message_id:
        await sales_group.remember_card(pool, g["id"], chosen.inline_message_id)


@router.chosen_inline_result(F.result_id.startswith(sales_showcase.INLINE_PREFIX))
async def on_sent_product(chosen: ChosenInlineResult, pool=None) -> None:
    p, ref = await _product(pool, chosen.result_id[len(sales_showcase.INLINE_PREFIX):])
    if p and chosen.inline_message_id:
        await sales_showcase.remember_card(pool, p, ref[1], chosen.inline_message_id)


async def _redraw(bot: Bot, inline_message_id: str, text: str, rows: list) -> None:
    try:
        await bot.edit_message_text(
            text=text, inline_message_id=inline_message_id, parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup.model_validate({"inline_keyboard": sales_group.telegram_rows(rows)}))
    except Exception:
        # Ничего не изменилось — Telegram отвечает «message is not modified».
        log.debug("sales_group_card: карточка не изменилась", exc_info=True)


@router.callback_query(F.data.startswith(sales_group.CARD_CALLBACK))
async def on_refresh(callback: CallbackQuery, bot: Bot, pool=None) -> None:
    g, ref = await _group(pool, (callback.data or "")[len(sales_group.CARD_CALLBACK):])
    if not g:
        await callback.answer("Компания не найдена")
        return
    price = sales_group._money(sales_group.group_price(g), g["currency"])
    await callback.answer(f"Нас {sales_group.people(g['members'])}, цена {price}")
    if callback.inline_message_id:
        if g["status"] == "open":
            await sales_group.remember_card(pool, g["id"], callback.inline_message_id)
        await _redraw(bot, callback.inline_message_id, sales_group.card_text(g), sales_group.live_buttons(g, ref[1]))


@router.callback_query(F.data.startswith(sales_showcase.CARD_CALLBACK))
async def on_refresh_product(callback: CallbackQuery, bot: Bot, pool=None) -> None:
    p, ref = await _product(pool, (callback.data or "")[len(sales_showcase.CARD_CALLBACK):])
    if not p:
        await callback.answer("Товар больше не продаётся")
        return
    await callback.answer("Цена актуальна" if p["on_sale"] else "Сейчас не продаётся")
    if callback.inline_message_id:
        await sales_showcase.remember_card(pool, p, ref[1], callback.inline_message_id)
        await _redraw(bot, callback.inline_message_id, sales_showcase.card_text(p),
                      sales_showcase.live_buttons(p, ref[1]))
