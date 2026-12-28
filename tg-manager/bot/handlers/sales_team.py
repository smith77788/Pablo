"""Команда продаж в главном боте: /team, приглашения по ссылке, смены.

Владелец приглашает людей одноразовой ссылкой и выдаёт роль; человек
открывает ссылку в главном боте Infragram и попадает в команду. Заявки ботов-
продавцов (services/sales_desk) получают те, кто на смене; если на смене
никого — владелец. Логика и права — services/sales_team.py.
"""
from __future__ import annotations

import html
import logging

import asyncpg
from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import TeamCb
from bot.utils.op_helpers import safe_answer
from bot.utils.owner_error import owner_error

log = logging.getLogger(__name__)
router = Router()

_MAX_ROWS = 10


def _back_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="👥 Команда", callback_data=TeamCb(action="menu"))
    return kb.as_markup()


def _name(m: dict) -> str:
    return (m.get("name") or "").strip() or f"ID {m['user_id']}"


async def _screen(pool, user_id: int) -> tuple[str, object]:
    from services import sales_team as st
    members = await st.list_members(pool, user_id)
    teams = await st.teams_of(pool, user_id)
    lines = ["👥 <b>Команда продаж</b>", "",
             "Заявки ваших ботов-продавцов получают люди на смене с подходящей "
             "ролью. Если на смене никого нет, заявки приходят вам."]
    kb = InlineKeyboardBuilder()
    sizes: list[int] = []
    if members:
        lines += ["", "<b>Ваша команда:</b>"]
        for m in members[:_MAX_ROWS]:
            shift = "на смене" if m["on_shift"] else "не на смене"
            lines.append(f"• {html.escape(_name(m))} — {st.ROLES[m['role']]}, {shift}")
            kb.button(text=f"✖️ Убрать {_name(m)[:24]}",
                      callback_data=TeamCb(action="rm", o=user_id, u=int(m["user_id"])))
            sizes.append(1)
    else:
        lines += ["", "Пока в команде только вы."]
    lines += ["", "Пригласить в команду:",
              "• <b>Администратор</b> — настройки точек, одобрения, приглашает людей",
              "• <b>Менеджер</b> — заказы и диалоги с клиентами",
              "• <b>Оператор</b> — только диалоги, которые взял сам"]
    for role in ("admin", "manager", "operator"):
        kb.button(text=f"➕ {st.ROLES[role]}",
                  callback_data=TeamCb(action="inv", role=role, o=user_id))
    sizes.append(3)
    for t in teams:
        owner = html.escape(t.get("owner_name") or f"ID {t['owner_id']}")
        shift = "на смене ✅" if t["on_shift"] else "не на смене"
        lines += ["", f"Вы в команде <b>{owner}</b>: {st.ROLES[t['role']]}, {shift}"]
        if t["role"] == "admin":
            for role in ("manager", "operator"):
                kb.button(text=f"➕ {st.ROLES[role]} к {owner[:16]}",
                          callback_data=TeamCb(action="inv", role=role, o=int(t["owner_id"])))
            sizes.append(2)
    if teams:
        on = any(t["on_shift"] for t in teams)
        kb.button(text="⏸ Уйти со смены" if on else "▶️ Выйти на смену",
                  callback_data=TeamCb(action="shift", v=0 if on else 1))
        sizes.append(1)
    kb.adjust(*sizes)
    return "\n".join(lines), kb.as_markup()


@router.message(Command("team"))
async def cmd_team(message: Message, pool: asyncpg.Pool) -> None:
    text, markup = await _screen(pool, message.from_user.id)
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(TeamCb.filter(F.action == "menu"))
async def cb_menu(call: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(call)
    text, markup = await _screen(pool, call.from_user.id)
    await call.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(TeamCb.filter(F.action == "inv"))
async def cb_invite(call: CallbackQuery, callback_data: TeamCb, pool: asyncpg.Pool) -> None:
    from services import sales_team as st
    try:
        code = await st.create_invite(pool, callback_data.o, call.from_user.id,
                                      callback_data.role)
    except st.TeamError as exc:
        await safe_answer(call, owner_error(exc, html_escape=False), show_alert=True)
        return
    me = await call.bot.get_me()
    link = st.invite_link(me.username, code)
    await safe_answer(call)
    await call.message.answer(
        f"🔗 Приглашение: <b>{st.ROLES[callback_data.role]}</b>\n\n"
        f"Отправьте эту ссылку человеку. Она одноразовая и действует 7 дней:\n{link}\n\n"
        "Человек откроет её в Telegram, нажмёт «Старт» и сразу попадёт в команду.",
        parse_mode="HTML", disable_web_page_preview=True, reply_markup=_back_kb())


@router.callback_query(TeamCb.filter(F.action == "rm"))
async def cb_remove(call: CallbackQuery, callback_data: TeamCb, pool: asyncpg.Pool) -> None:
    from services import sales_team as st
    try:
        ok = await st.remove_member(pool, callback_data.o, call.from_user.id, callback_data.u)
    except st.TeamError as exc:
        await safe_answer(call, owner_error(exc, html_escape=False), show_alert=True)
        return
    await safe_answer(call, "Человек убран из команды" if ok else "Этого человека уже нет в команде")
    text, markup = await _screen(pool, call.from_user.id)
    try:
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        log.debug("sales_team: экран не обновлён", exc_info=True)


@router.callback_query(TeamCb.filter(F.action == "shift"))
async def cb_shift(call: CallbackQuery, callback_data: TeamCb, pool: asyncpg.Pool) -> None:
    from services import sales_team as st
    n = await st.set_shift(pool, call.from_user.id, bool(callback_data.v))
    if not n:
        await safe_answer(call, "Вы не состоите ни в одной команде", show_alert=True)
        return
    await safe_answer(call, "Вы на смене: заявки будут приходить сюда" if callback_data.v
                      else "Вы не на смене: заявки сюда приходить не будут")
    # Передача смены за 30 секунд (services/shift_handover): уходящему — что
    # осталось за ним, приходящему — что за ним числится.
    try:
        from services import shift_handover as _ho
        await _ho.notify(pool, call.bot, call.from_user.id, leaving=not callback_data.v)
    except Exception:
        log.debug("sales_team: сводка смены не отправлена", exc_info=True)
    text, markup = await _screen(pool, call.from_user.id)
    try:
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        log.debug("sales_team: экран не обновлён", exc_info=True)


@router.message(CommandStart(deep_link=True, magic=F.args.startswith("team_")))
async def start_team_invite(message: Message, command: CommandObject,
                            pool: asyncpg.Pool) -> None:
    """Ссылка-приглашение: /start team_<код>."""
    from database import db
    from services import sales_team as st
    if message.chat.type != "private":
        return
    u = message.from_user
    try:
        await db.register_or_update_user(pool, u.id, u.username, u.first_name or "")
    except Exception:
        log.warning("sales_team: регистрация вступающего не удалась uid=%s", u.id)
    name = " ".join(p for p in (u.first_name or "", u.last_name or "") if p) or (
        "@" + u.username if u.username else "")
    try:
        res = await st.accept_invite(pool, (command.args or "")[len(st.INVITE_PREFIX):],
                                     u.id, name)
    except st.TeamError as exc:
        await message.answer("❌ " + owner_error(exc))
        return
    role = st.ROLES[res["role"]]
    await message.answer(
        f"👥 Вы в команде продаж: <b>{role}</b>.\n\n"
        "Заявки ботов-продавцов будут приходить сюда. Чтобы ответить клиенту, "
        "ответьте на сообщение с заявкой. Уйти со смены и вернуться — в /team.",
        parse_mode="HTML")
    try:
        who = html.escape(name or f"ID {u.id}")
        await message.bot.send_message(
            res["owner_id"], f"👥 {who} теперь в команде продаж: <b>{role}</b>. "
                             "Состав команды — /team", parse_mode="HTML")
    except Exception:
        log.info("sales_team: владелец %s не получил уведомление о вступлении", res["owner_id"])
