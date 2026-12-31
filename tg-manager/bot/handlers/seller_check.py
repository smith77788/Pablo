"""Проверка продавца пересылкой: /seller или ссылка ?start=seller.

Покупатель пересылает сообщение продавца — бот отвечает фактами
(services/seller_check). Продавец здесь же открывает свою историю продаж.
"""
from __future__ import annotations

import logging

import asyncpg
from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (CallbackQuery, Message, MessageOriginChannel, MessageOriginChat,
                           MessageOriginHiddenUser, MessageOriginUser)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import SellerCb
from bot.states import SellerCheckFSM
from bot.utils.op_helpers import cancel_kb
from services import seller_check as sc

log = logging.getLogger(__name__)
router = Router()

ASK = ("🔎 <b>Проверка продавца</b>\n\n"
       "Перешлите сюда сообщение продавца или его пост: покажу возраст аккаунта, "
       "историю продаж в Infragram, если продавец её открыл, и признаки известных "
       "схем в тексте.")


async def _menu_kb(pool, user_id: int):
    from bot.callbacks import BmCb
    kb = InlineKeyboardBuilder()
    has_orders = await pool.fetchval(
        "SELECT EXISTS(SELECT 1 FROM bot_sales_orders WHERE owner_id=$1 AND status='done')",
        int(user_id))
    if has_orders:
        if await sc.is_published(pool, user_id):
            kb.button(text="🙈 Скрыть мою историю продаж", callback_data=SellerCb(action="unpub"))
        else:
            kb.button(text="✅ Открыть мою историю продаж", callback_data=SellerCb(action="pub"))
    has_shop = await pool.fetchval(
        "SELECT EXISTS(SELECT 1 FROM bot_sales_personas WHERE owner_id=$1 "
        "AND bot_id IS NOT NULL)", int(user_id))
    if has_shop:
        from services import net_search
        if await net_search.in_search(pool, user_id):
            kb.button(text="🙈 Убрать товары из поиска в чатах",
                      callback_data=SellerCb(action="unsearch"))
        else:
            kb.button(text="🛍 Показывать товары в поиске из любого чата",
                      callback_data=SellerCb(action="search"))
    if has_shop:
        from services import join_lead
        if await join_lead.enabled(pool, user_id):
            kb.button(text="🙈 Не писать подавшим заявку",
                      callback_data=SellerCb(action="unjoin"))
        else:
            kb.button(text="🤝 Писать подавшим заявку в мой канал",
                      callback_data=SellerCb(action="join"))
    if has_shop:
        # Вечерняя распродажа остатков (services/evening_sale): скидку видят
        # только те, кто сам искал этот товар и оставил поручение.
        from services import evening_sale as _es
        persona_id = await pool.fetchval(
            "SELECT id FROM bot_sales_personas WHERE owner_id=$1 AND bot_id IS NOT NULL "
            " AND is_active ORDER BY id LIMIT 1", int(user_id))
        rule = await _es.rule_of(pool, int(persona_id)) if persona_id else None
        if rule and rule.get("enabled"):
            kb.button(text="🌙 Выключить вечернюю распродажу",
                      callback_data=SellerCb(action="unevening"))
        else:
            kb.button(text="🌙 Вечерняя распродажа остатков",
                      callback_data=SellerCb(action="evening"))
    if has_shop:
        # Голос клиента в работу (services/voice_to_work): расшифровка, суть и
        # черновик ответа человеку, который ведёт диалог.
        from services import voice_to_work as _vtw
        if await _vtw.enabled(pool, user_id):
            kb.button(text="🎧 Не расшифровывать голосовые",
                      callback_data=SellerCb(action="unvoice"))
        else:
            kb.button(text="🎧 Расшифровывать голосовые клиентов",
                      callback_data=SellerCb(action="voice"))
    kb.button(text="✖️ Отменить", callback_data=BmCb(action="main"))
    kb.adjust(1)
    return kb.as_markup()


async def _ask(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    await state.set_state(SellerCheckFSM.waiting)
    await message.answer(ASK, parse_mode="HTML",
                         reply_markup=await _menu_kb(pool, message.from_user.id))


@router.message(Command("seller"))
async def cmd_seller(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    await _ask(message, state, pool)


@router.message(CommandStart(deep_link=True, magic=F.args == "seller"))
async def start_seller(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    await _ask(message, state, pool)


def _who(origin) -> tuple[int | None, str, str]:
    """(id, kind, имя) из пересылки."""
    if isinstance(origin, MessageOriginUser):
        u = origin.sender_user
        return u.id, ("bot" if u.is_bot else "user"), u.full_name or ""
    if isinstance(origin, MessageOriginChannel):
        return origin.chat.id, "channel", origin.chat.title or ""
    if isinstance(origin, MessageOriginChat):
        return origin.sender_chat.id, "chat", origin.sender_chat.title or ""
    if isinstance(origin, MessageOriginHiddenUser):
        return None, "hidden", origin.sender_user_name or ""
    return None, "", ""


@router.message(SellerCheckFSM.waiting, F.forward_origin)
async def got_forward(message: Message, pool: asyncpg.Pool) -> None:
    tg_id, kind, name = _who(message.forward_origin)
    text = message.text or message.caption or ""
    flags = sc.scan(text)
    days = sc.age_days(tg_id) if kind in ("user", "bot") else None
    try:
        prof = await sc.profile(pool, tg_id) if tg_id else None
    except Exception:
        log.warning("seller_check: история продаж не прочиталась", exc_info=True)
        prof = None
    out = sc.render(name, kind, days, flags, prof)
    if kind == "hidden":
        out += ("\n\nℹ️ Продавец скрыл профиль в пересылках, поэтому возраст аккаунта "
                "не виден. Это само по себе не плохо, но проверить его сложнее.")
    kb = InlineKeyboardBuilder()
    kb.button(text="🔎 Проверить ещё", callback_data=SellerCb(action="again"))
    await message.answer(out, parse_mode="HTML", reply_markup=kb.as_markup())


@router.message(SellerCheckFSM.waiting)
async def not_forward(message: Message) -> None:
    await message.answer("Нужна именно пересылка: нажмите на сообщение продавца, "
                         "«Переслать» и выберите этот чат.", reply_markup=cancel_kb())


@router.callback_query(SellerCb.filter(F.action == "again"))
async def cb_again(call: CallbackQuery, state: FSMContext, pool: asyncpg.Pool) -> None:
    await state.set_state(SellerCheckFSM.waiting)
    await call.message.answer(ASK, parse_mode="HTML",
                              reply_markup=await _menu_kb(pool, call.from_user.id))
    await call.answer()


@router.callback_query(SellerCb.filter(F.action.in_({"search", "unsearch"})))
async def cb_search(call: CallbackQuery, callback_data: SellerCb, pool: asyncpg.Pool) -> None:
    from services import net_search
    on = callback_data.action == "search"
    await net_search.set_in_search(pool, call.from_user.id, on)
    if on:
        me = await call.bot.get_me()
        txt = ("🛍 Товары в поиске. Когда в любом чате кто-то напишет "
               f"«@{me.username} что ищет», ваши подходящие товары в наличии попадут в "
               "ответ с кнопкой написать вашему менеджеру.")
    else:
        txt = "🙈 Товары убраны из поиска в чатах."
    await call.message.answer(txt, reply_markup=await _menu_kb(pool, call.from_user.id))
    await call.answer()


@router.callback_query(SellerCb.filter(F.action.in_({"join", "unjoin"})))
async def cb_join(call: CallbackQuery, callback_data: SellerCb, pool: asyncpg.Pool) -> None:
    from services import join_lead
    on = callback_data.action == "join"
    await join_lead.set_enabled(pool, call.from_user.id, on)
    txt = ("🤝 Включено. Когда человек подаст заявку в канал или группу, где бот вашего "
           "менеджера продаж — админ, менеджер напишет ему и спросит, что он ищет. "
           "Заявки одобряете вы, как раньше." if on else
           "🙈 Менеджер больше не пишет подавшим заявку.")
    await call.message.answer(txt, reply_markup=await _menu_kb(pool, call.from_user.id))
    await call.answer()


@router.callback_query(SellerCb.filter(F.action.in_({"voice", "unvoice"})))
async def cb_voice(call: CallbackQuery, callback_data: SellerCb,
                   pool: asyncpg.Pool) -> None:
    from services import voice_to_work as _vtw
    on = callback_data.action == "voice"
    await _vtw.set_enabled(pool, call.from_user.id, on)
    if on:
        txt = ("🎧 Включено. Когда клиент пришлёт голосовое в диалог, который ведёте "
               "вы, придёт расшифровка, одна строка сути и черновик ответа. "
               "Клиенту черновик уйдёт только после вашего нажатия, а само "
               "голосовое придёт следом — если расшифровка соврёт.")
        from services.sales_senses import SPEECH_UNAVAILABLE, speech_ready
        if not speech_ready():
            txt += "\n\nСейчас расшифровки не будет: " + SPEECH_UNAVAILABLE[0].lower() \
                + SPEECH_UNAVAILABLE[1:] + " Пока придёт сам файл."
    else:
        txt = "🎧 Голосовые больше не расшифровываются: придёт сам файл, как раньше."
    await call.message.answer(txt, reply_markup=await _menu_kb(pool, call.from_user.id))
    await call.answer()


@router.callback_query(SellerCb.filter(F.action.in_({"evening", "unevening"})))
async def cb_evening(call: CallbackQuery, callback_data: SellerCb,
                     pool: asyncpg.Pool) -> None:
    from services import evening_sale as _es
    on = callback_data.action == "evening"
    persona = await pool.fetchrow(
        "SELECT id, discount_max_percent FROM bot_sales_personas "
        " WHERE owner_id=$1 AND bot_id IS NOT NULL AND is_active ORDER BY id LIMIT 1",
        call.from_user.id)
    if not persona:
        await call.answer("Сначала подключите менеджера продаж", show_alert=True)
        return
    await _es.set_rule(pool, int(persona["id"]), call.from_user.id, enabled=on)
    cap = int(persona["discount_max_percent"] or 0)
    if on and cap <= 0:
        txt = ("🌙 Распродажа включена, но скидку назначаете вы: в настройках менеджера "
               "продаж пока стоит потолок скидки 0%. Пока он нулевой, никому ничего "
               "не уйдёт — цену за вас мы не придумываем.")
    elif on:
        txt = (f"🌙 Включено. С 19:00 остатки в наличии будут предлагаться со скидкой, "
               f"которая растёт к ночи, но никогда не выше вашего потолка — {cap}%.\n\n"
               "Пишем только тем, кто сам искал такое и оставил поручение: один человек — "
               "одно предложение по товару в сутки. Это не рассылка.")
    else:
        txt = "🌙 Вечерняя распродажа выключена."
    await call.message.answer(txt, reply_markup=await _menu_kb(pool, call.from_user.id))
    await call.answer()


@router.callback_query(SellerCb.filter(F.action.in_({"pub", "unpub"})))
async def cb_pub(call: CallbackQuery, callback_data: SellerCb, pool: asyncpg.Pool) -> None:
    on = callback_data.action == "pub"
    await sc.set_published(pool, call.from_user.id, on)
    if on:
        me = await call.bot.get_me()
        txt = ("✅ История продаж открыта. Покупатель, который перешлёт ваше сообщение, "
               "увидит число выполненных заказов и покупателей за полгода. Переписки и "
               "имена покупателей не видны никому.\n\n"
               "Поставьте в описание профиля или канала строку, чтобы покупатели "
               "проверяли вас сами:\n"
               f"<code>Проверить продавца: t.me/{me.username}?start=seller</code>")
    else:
        txt = "🙈 История продаж скрыта."
    await call.message.answer(txt, parse_mode="HTML",
                              reply_markup=await _menu_kb(pool, call.from_user.id))
    await call.answer()
