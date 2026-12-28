"""Ядро сообщества в основном боте: вход по заявке, /level, /invite, /connect, кнопки.

Логика и границы — в `services/community_core` и `services/community_connect`;
здесь только разбор апдейтов. Роутер стоит раньше `join_requests`: заявку,
которую движок не обслуживает, он отдаёт дальше (SkipHandler), и владелец
получает обычное уведомление.
"""
from __future__ import annotations

import html
import logging

import aiohttp
import asyncpg
from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery, ChatJoinRequest, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Message,
)

from bot.handlers.community_society import HELP, _name, _need
from bot.utils.owner_error import owner_error
from services import community_builder as cb
from services import community_connect as conn_svc
from services import community_core as core
from services import community_growth as growth
from services import community_society as soc

log = logging.getLogger(__name__)
router = Router(name="community_core")

_GROUP = {"group", "supergroup"}
HELP_MORE = (
    "\n\n/level — ваше место, статусы и чего не хватает до следующего\n"
    "/invite — личная ссылка для друзей и что она вам даёт\n"
    "/connect @имя зачем — познакомить двоих (ответом на сообщение первого)"
)


class CbGrowthCb(CallbackData, prefix="cbgr"):
    """Личная ссылка для того, кто ждёт входа. Прав не даёт: ссылка всегда
    создаётся на id нажавшего."""
    cid: int


class CbConnectCb(CallbackData, prefix="cbcn"):
    """Ответ стороны знакомства; права — по id нажавшего. Строку собирает
    `community_connect.callback`."""
    action: str        # ok | no | deal | useful | none
    cid: int


class CbStatusCb(CallbackData, prefix="cbst"):
    """Решение владельца по статусу. Строку собирает `community_core.status_callback`."""
    action: str        # ok | no
    status: str
    cid: int
    tg: int


def _api(http: aiohttp.ClientSession) -> cb.BotApiTelegram:
    from config import BOT_TOKEN
    return cb.BotApiTelegram(http, BOT_TOKEN)


@router.chat_join_request()
async def on_gate_request(event: ChatJoinRequest, bot: Bot, pool: asyncpg.Pool,
                          http: aiohttp.ClientSession) -> None:
    """Своих впускаем, новому присылаем условия и счёт."""
    com = await cb.community_by_chat(pool, event.chat.id)
    s = com and await core.active_settings(pool, com["id"])
    if not s:
        raise SkipHandler
    u = event.from_user
    st = await core.standing(pool, s, u.id)
    await growth.remember_inviter(pool, com["id"], u.id, event.invite_link.invite_link if event.invite_link else "")
    if st["banned"]:
        raise SkipHandler  # решает владелец
    if not st["allowed"]:
        st["seat_no"] = await core.claim_return(pool, s, u.id, u.username or "")
    if st["allowed"] or st["seat_no"]:
        await event.approve()
        text = core.welcome_text(com["title"], seat_no=st["seat_no"],
                                 until=st["until"] if not st["statuses"] and not st["moderator"] else None)
        more = await growth.engine_button(pool, com["owner_id"], s, (await bot.me()).username or "")
        try:
            await bot.send_message(event.user_chat_id, text, reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(**b) for b in more]]) if more else None)
        except Exception:  # noqa: BLE001 — человек уже внутри, сообщение вторично
            log.info("community_core: приветствие не доставлено", exc_info=True)
        return
    if s["open_entry"] and not core.paid(s, "join") and not st["until"]:
        await event.approve()
        rows = []
        text = core.welcome_text(com["title"])
        if s["invite_seat"]:
            text += (f"\n\nХотите место в первом составе и метку у имени? Приведите друзей: {s['invite_seat']}. "
                     "Личная ссылка — по кнопке.")
            rows.append([InlineKeyboardButton(text="Моя ссылка для друзей",
                                              callback_data=CbGrowthCb(cid=com["id"]).pack())])
        more = await growth.engine_button(pool, com["owner_id"], s, (await bot.me()).username or "")
        rows += [[InlineKeyboardButton(**b)] for b in more]
        try:
            await bot.send_message(event.user_chat_id, text,
                                   reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)
        except Exception:  # noqa: BLE001 — человек уже внутри, сообщение вторично
            log.info("community_core: приветствие не доставлено", exc_info=True)
        return
    inv = await core.open_invoice(pool, http, s, u.id, com["title"])
    if not inv:
        raise SkipHandler
    title = html.escape(com["title"])
    usdt = bool(inv.get("usdt"))
    if inv["kind"] == "founder":
        async with pool.acquire() as c:
            free = max(1, s["founder_limit"] - await core.taken(c, com["id"], u.id))
        hold = core.USDT_HOLD_MINUTES if usdt else core.HOLD_MINUTES
        text = (f"👋 Вы подали заявку в «{title}».\n\nСейчас собирается первый состав, свободно мест: {free}. "
                f"Один платёж, доступ бессрочный, без продлений.\n\nМесто держим за вами {hold} минут. "
                "После оплаты заявка примется сама.")
    elif inv["kind"] == "renew":
        text = f"👋 С возвращением в «{title}». Продлите доступ на {inv['period_days']} дн., и заявка примется сама."
    else:
        renew = core.price(s, "renew")
        later = (f", затем {renew['usdt']} USDT за {s['period_days']} дн." if renew and renew["usdt"] else
                 f", затем {renew['stars']} ⭐ за {s['period_days']} дн." if renew else "")
        text = (f"👋 Вы подали заявку в «{title}».\n\nВступление {core.price_text(inv)} на {inv['period_days']} дн.{later} "
                "После оплаты заявка примется сама.")
    if usdt:
        # USDT: сумма до цента и адрес с кнопками «скопировать»; засчитает автопроверка.
        text += "\n\n" + core.usdt_pay_text(inv)
        rows = [[InlineKeyboardButton(text=b["text"], copy_text=CopyTextButton(text=b["copy_text"]["text"]))
                 for b in line] for line in core.usdt_pay_buttons(inv)]
    else:
        rows = [[InlineKeyboardButton(text=f"Оплатить {inv['stars']} ⭐", url=inv["link"])]]
    if inv["kind"] == "founder" and s["invite_seat"]:
        rows.append([InlineKeyboardButton(text=f"Бесплатно: привести друзей ({s['invite_seat']})",
                                          callback_data=CbGrowthCb(cid=com["id"]).pack())])
    try:
        await bot.send_message(event.user_chat_id, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    except Exception:  # noqa: BLE001 — условия не дошли: пусть заявку увидит владелец
        log.info("community_core: условия входа не доставлены", exc_info=True)
        raise SkipHandler from None


@router.callback_query(CbGrowthCb.filter())
async def cb_growth(callback: CallbackQuery, callback_data: CbGrowthCb, pool: asyncpg.Pool,
                    http: aiohttp.ClientSession) -> None:
    """Ссылка тому, кто ещё не вошёл: очередь на вход сама зовёт новых."""
    com = await core.community_of(pool, callback_data.cid)
    s = com and await core.active_settings(pool, com["id"])
    if not s or not callback.message:
        await callback.answer("Приглашения сейчас закрыты", show_alert=True)
        return
    try:
        text, markup = await growth.invite_card(pool, _api(http), com, s, callback.from_user.id)
    except cb.TgError:
        await callback.answer("Не удалось создать ссылку. Попробуйте через минуту.", show_alert=True)
        return
    # Кнопка бывает и в группе: личная ссылка уходит человеку в личку.
    try:
        await callback.bot.send_message(callback.from_user.id, text, disable_web_page_preview=True,
                                        reply_markup=InlineKeyboardMarkup.model_validate(markup))
    except Exception:  # noqa: BLE001 — бота человек ещё не открывал
        log.info("community_core: личная ссылка не доставлена", exc_info=True)
        await callback.answer("Не могу написать вам первым. Отправьте в группе /invite, ссылка придёт ответом.",
                              show_alert=True)
        return
    await callback.answer("Ссылка у вас в личных сообщениях")


@router.message(Command("invite"), F.chat.type.in_(_GROUP))
async def cmd_invite(message: Message, pool: asyncpg.Pool, http: aiohttp.ClientSession) -> None:
    com = await _need(message, pool)
    s = await core.active_settings(pool, com["id"])
    if not s or not message.from_user or message.from_user.is_bot:
        raise SkipHandler
    try:
        text, markup = await growth.invite_card(pool, _api(http), com, s, message.from_user.id)
    except cb.TgError as e:
        await message.reply("Не удалось создать ссылку: " + html.escape(cb.describe_tg_error(e.description)))
        return
    await message.reply(text, reply_markup=InlineKeyboardMarkup.model_validate(markup), disable_web_page_preview=True)


@router.message(Command("help"), F.chat.type.in_(_GROUP))
async def cmd_help(message: Message, pool: asyncpg.Pool) -> None:
    com = await _need(message, pool)
    if not await core.active_settings(pool, com["id"]):
        raise SkipHandler
    await message.reply(HELP + HELP_MORE)


@router.message(Command("level"), F.chat.type.in_(_GROUP))
async def cmd_level(message: Message, pool: asyncpg.Pool) -> None:
    com = await _need(message, pool)
    s = await core.active_settings(pool, com["id"])
    u = message.reply_to_message.from_user if message.reply_to_message else message.from_user
    if not s or not u or u.is_bot:
        raise SkipHandler
    if message.from_user and u.id != message.from_user.id and await pool.fetchval(
            "SELECT visibility='admins' FROM cb_members WHERE community_id=$1 AND tg_user_id=$2", com["id"], u.id):
        await message.reply("Участник скрыл свой профиль.")
        return
    await message.reply(await core.card(pool, s, u.id, _name(u)))


async def _second(message: Message, command: CommandObject, pool: asyncpg.Pool, cid: int) -> tuple[int | None, str]:
    """Второй участник из текста команды: @имя или упоминание без имени."""
    text = (command.args or "").strip()
    for e in message.entities or []:
        if e.type == "text_mention" and e.user:
            return e.user.id, text.replace(e.extract_from(message.text or ""), "", 1).strip()
    first, _, rest = text.partition(" ")
    if not first.startswith("@"):
        return None, text
    tg = await pool.fetchval("SELECT tg_user_id FROM cb_members WHERE community_id=$1 AND lower(username)=$2 "
                             "AND in_chat ORDER BY last_seen_at DESC NULLS LAST LIMIT 1", cid, first[1:].lower())
    return tg, rest.strip()


@router.message(Command("connect"), F.chat.type.in_(_GROUP))
async def cmd_connect(message: Message, command: CommandObject, pool: asyncpg.Pool,
                      http: aiohttp.ClientSession) -> None:
    com = await _need(message, pool)
    if not await core.active_settings(pool, com["id"]):
        raise SkipHandler
    a = message.reply_to_message.from_user if message.reply_to_message else None
    second, reason = await _second(message, command, pool, com["id"])
    if not a or a.is_bot or not second or not message.from_user:
        await message.reply("Ответьте на сообщение одного участника и назовите второго:\n"
                            "<code>/connect @имя зачем им знать друг друга</code>")
        return
    await soc.touch_member(pool, com["id"], a.id, username=a.username or "", full_name=_name(a))
    try:
        c = await conn_svc.create(pool, com["id"], broker=message.from_user.id, first=a.id, second=second,
                                  reason=reason)
    except ValueError as e:
        await message.reply(owner_error(e))
        return
    if await conn_svc.send_requests(pool, _api(http), com, c):
        await message.reply("🔗 Спросил обоих в личных сообщениях. Контакты откроются, если согласятся оба.")
    else:
        await message.reply("Не дошло: один из них ни разу не открывал бота. Попросите его нажать «Старт» "
                            "в личке с ботом и повторите.")


@router.callback_query(CbConnectCb.filter())
async def cb_connect(callback: CallbackQuery, callback_data: CbConnectCb, pool: asyncpg.Pool,
                     http: aiohttp.ClientSession) -> None:
    act, who = callback_data.action, callback.from_user.id
    if act in ("ok", "no"):
        c = await conn_svc.decide(pool, callback_data.cid, who, act == "ok")
        if not c:
            await callback.answer("Запрос уже закрыт", show_alert=True)
            return
        await callback.answer({"accepted": "Знакомим", "pending": "Ждём второго"}.get(c["status"], "Хорошо, не сейчас"))
        if c["status"] == "accepted":
            await conn_svc.announce(pool, _api(http), c)
    elif not await conn_svc.set_result(pool, callback_data.cid, who, act):
        await callback.answer("Ответ уже записан", show_alert=True)
        return
    else:
        await callback.answer("Спасибо, записал")
    await _drop_buttons(callback)


@router.callback_query(CbStatusCb.filter())
async def cb_status(callback: CallbackQuery, callback_data: CbStatusCb, pool: asyncpg.Pool,
                    http: aiohttp.ClientSession) -> None:
    com = await cb.get_community(pool, callback.from_user.id, callback_data.cid)
    if not com:
        await callback.answer("Решает только владелец сообщества", show_alert=True)
        return
    ok = callback_data.action == "ok"
    try:
        done = await core.decide_status(pool, com["id"], callback_data.tg, callback_data.status,
                                        "approve" if ok else "reject")
    except ValueError as e:
        await callback.answer(owner_error(e, html_escape=False), show_alert=True)
        return
    await callback.answer(("Статус выдан" if ok else "Отложено на месяц") if done else "Уже решено")
    await _drop_buttons(callback)
    s = await core.active_settings(pool, com["id"])
    if done and ok and s:
        await core.sync_tag(pool, _api(http), com, s, callback_data.tg)


async def _drop_buttons(callback: CallbackQuery) -> None:
    try:
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001 — кнопки останутся, решение уже записано
        log.debug("community_core: кнопки не убраны", exc_info=True)
