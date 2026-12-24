"""Живой агент сообщества: ответы на вопросы в чате без команд.

Отдельный роутер с самым низким приоритетом: обычный текст (не команда) в
привязанной к Community Builder группе доходит сюда, когда его не взял ни один
командный обработчик. Это НАБЛЮДАТЕЛЬ, а не обработчик — в конце всегда
SkipHandler, поэтому сообщение идёт дальше по роутерам нетронутым (учёт
активности, нуджи, модерация).

Вся логика отбора, темпа и ответа — в `services/community_live`, эстафеты
вопросов — в `services/community_relay`; здесь только тонкая привязка к aiogram.
"""
from __future__ import annotations

import logging
from typing import Any

import asyncpg
from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import CommandObject, CommandStart
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from bot.handlers.community_society import _community, _name
from bot.utils.owner_error import owner_error
from services import community_relay as relay

log = logging.getLogger(__name__)
router = Router()
# Вход по ссылке на вопрос: подключается раньше общего /start.
guest_router = Router()

_GROUP = {"group", "supergroup"}
_BOT_ME: dict[str, Any] = {}


class CbHelpedCb(CallbackData, prefix="cbqa"):
    """«Помог ответ: …» под вопросом. Права — по id нажавшего."""
    aid: int


async def _bot_username(bot: Bot) -> str:
    if "u" not in _BOT_ME:
        try:
            me = await bot.get_me()
            _BOT_ME["u"] = me.username or ""
        except Exception:  # noqa: BLE001 — без имени упоминание не распознаём, реплай работает
            return _BOT_ME.get("u", "")
    return _BOT_ME["u"]


def _thread(message: Message) -> int | None:
    return message.message_thread_id if message.is_topic_message else None


async def _question_markup(bot: Bot, com: dict[str, Any], q: dict[str, Any], *,
                           solved: bool = False) -> InlineKeyboardMarkup | None:
    """Кнопки под вопросом: чей ответ помог и «позвать знающего» / «поделиться»."""
    rows = [[InlineKeyboardButton(text=f"✅ Помог ответ: {(a['author_name'] or 'участник')[:40]}",
                                  callback_data=CbHelpedCb(aid=a["id"]).pack())] for a in q.get("answers") or []]
    bu = await _bot_username(bot)
    if bu and (com.get("ai_settings") or {}).get("relay_share"):
        rows.append([InlineKeyboardButton(
            text="📤 Поделиться ответом" if solved else "📨 Позвать знающего",
            url=relay.share_url(bu, q["share_token"], q["question"], solved=solved))])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def _take_answer(message: Message, bot: Bot, pool: asyncpg.Pool, com: dict[str, Any]) -> bool:
    """Реплай на вопрос эстафеты: сохранить и показать автору вопроса кнопку."""
    r, u = message.reply_to_message, message.from_user
    if not r or not u:
        return False
    q = await relay.note_answer(pool, com["id"], reply_to=r.message_id, message_id=message.message_id,
                                author_tg=u.id, author_name=_name(u), text=message.text or message.caption or "")
    if not q:
        return False
    if q["bot_message_id"]:
        await bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=int(q["bot_message_id"]),
                                            reply_markup=await _question_markup(bot, com, q))
    return True


async def _relay(message: Message, bot: Bot, pool: asyncpg.Pool, com: dict[str, Any], res: dict[str, Any]) -> None:
    u = message.from_user
    q = await relay.open_question(pool, com["id"], question=res["relay"], message_id=message.message_id,
                                  thread_id=_thread(message), asker_tg=u.id, asker_name=_name(u))
    if not q:
        return
    # Свободный вопрос, на который звать некого и который нельзя переслать, бот
    # не комментирует: он уже в списке владельца. На прямое обращение отвечает всегда.
    can_share = q["quota"] and bool((com.get("ai_settings") or {}).get("relay_share"))
    if not (q["experts"] or res["addressed"] or can_share):
        return
    sent = await message.reply(
        relay.call_text(q["experts"], emoji=bool((com.get("ai_settings") or {}).get("emoji", True))),
        parse_mode="HTML", reply_markup=await _question_markup(bot, com, q))
    await relay.attach_message(pool, q["id"], sent.message_id, [int(m["tg_user_id"]) for m in q["experts"]])


async def _is_member(bot: Bot, chat_id: int, user_id: int) -> bool:
    """Был ли человек в чате до перехода. Не узнали — считаем, что был:
    счётчик приведённых людей лучше занизить, чем приукрасить."""
    try:
        m = await bot.get_chat_member(chat_id, user_id)
    except Exception:  # noqa: BLE001 — отказ Telegram не мешает показать вопрос
        return True
    return m.status in ("creator", "administrator", "member") or bool(getattr(m, "is_member", False))


@guest_router.message(CommandStart(deep_link=True, magic=F.args.startswith(relay.START_PREFIX)),
                      F.chat.type == "private")
async def guest_start(message: Message, command: CommandObject, bot: Bot, pool: asyncpg.Pool) -> None:
    """Человек пришёл по пересланному вопросу: показать вопрос и дверь в чат."""
    q = await relay.shared_question(pool, (command.args or "")[len(relay.START_PREFIX):])
    if not q:
        await message.answer("Этот вопрос уже закрыт или ссылка больше не действует.")
        return
    chat_id, u = int(q["tg_chat_id"]), message.from_user
    member = await _is_member(bot, chat_id, u.id)
    await relay.note_visit(pool, q["id"], u.id, was_member=member)
    link = q["invite_link"]
    if not member and not link:
        try:
            link = (await bot.create_chat_invite_link(chat_id, name="Вопрос-приглашение")).invite_link
            await relay.save_invite(pool, q["id"], link)
        except Exception:  # noqa: BLE001 — у бота нет права приглашать; вопрос всё равно показываем
            log.warning("relay invite link failed chat=%s", chat_id, exc_info=True)
    from services.community_brain import message_link
    rows = []
    if not member and link:
        rows.append([InlineKeyboardButton(text="🚪 Вступить в чат", url=link)])
    rows.append([InlineKeyboardButton(text="💬 Открыть вопрос в чате",
                                      url=message_link(chat_id, q["tg_thread_id"], q["tg_message_id"]))])
    await message.answer(relay.guest_text(q), parse_mode="HTML",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(CbHelpedCb.filter())
async def cb_helped(callback: CallbackQuery, callback_data: CbHelpedCb, bot: Bot, pool: asyncpg.Pool) -> None:
    try:
        res = await relay.accept(pool, callback_data.aid, by_tg=callback.from_user.id)
    except ValueError as e:
        await callback.answer(owner_error(e, html_escape=False), show_alert=True)
        return
    await callback.answer("Спасибо! Ответ передан куратору знаний")
    try:
        if callback.message:
            com = await _community(pool, callback.message.chat.id) or {}
            await callback.message.edit_text(relay.accepted_text(res), parse_mode="HTML",
                                             reply_markup=await _question_markup(bot, com, res, solved=True))
    except Exception:  # noqa: BLE001 — решение уже записано, старое сообщение могло не редактироваться
        log.debug("relay message edit failed", exc_info=True)


@router.message(F.chat.type.in_(_GROUP), F.text | F.caption)
async def live_answer(message: Message, bot: Bot, pool: asyncpg.Pool) -> None:
    text = message.text or message.caption or ""
    u = message.from_user
    if not text.startswith("/") and u and not u.is_bot:
        try:
            com = await _community(pool, message.chat.id)
            if com and (com.get("ai_settings") or {}).get("live_answers"):
                from services import community_live
                if com["ai_settings"].get("live_relay") and await _take_answer(message, bot, pool, com):
                    raise SkipHandler
                bu = await _bot_username(bot)
                reply_to_bot = community_live.replied_to_bot(message, bu)
                res = await community_live.respond(
                    pool, com, text=text, chat_id=message.chat.id, user_id=u.id,
                    bot_username=bu, is_reply_to_bot=reply_to_bot, message_id=message.message_id,
                    in_dialog=community_live.replied_to_person(message))
                if res and res.get("relay"):
                    await _relay(message, bot, pool, com, res)
                elif res:
                    # Длинный ответ приходит несколькими сообщениями по порядку.
                    for part in res.get("parts") or [res["text"]]:
                        await message.reply(part, parse_mode=res.get("parse_mode"),
                                            link_preview_options=LinkPreviewOptions(is_disabled=True))
        except SkipHandler:
            raise
        except Exception:  # noqa: BLE001 — живой ответ не должен ронять обработку чата
            log.debug("community live answer failed", exc_info=True)
    raise SkipHandler
