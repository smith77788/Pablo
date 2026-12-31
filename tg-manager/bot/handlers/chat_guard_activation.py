"""Пост «Модератор активирован» в группе и его кнопки быстрых действий.

Бот стал админом группы → один оформленный пост в формате публикаций ИИ
(services/guard_welcome поверх services/community_post_format). Кнопки внутри
поста сразу переключают защиту чата; нажать их может только админ этого чата,
после нажатия пост перерисовывается. Бот уже был админом и поменялись лишь права —
пост не повторяется, а короткая заметка уходит, только если это меняет работу.

Вынесено из bot/handlers/chat_guard.py (монолит заморожен); панель /guard,
проверка админа и deeplink прав берутся оттуда.
"""
from __future__ import annotations

import contextlib
import html
import logging

import asyncpg
from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import CheckupCb, GuardCb
from bot.handlers.chat_guard import (_ADMIN_STATUSES, _WANT_RIGHTS, _is_chat_admin,
                                     _panel_kb, _panel_text)
from services import chat_guard as cg
from services import guard_welcome as gw
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)
router = Router()


async def on_promoted(bot: Bot, chat, old, new, settings: dict, *,
                      pool: asyncpg.Pool | None = None, owner_id: int = 0) -> None:
    """Вызов из on_my_status, когда бот (снова) админ группы."""
    missing = gw.missing_rights(new)
    if getattr(old, "status", "") in _ADMIN_STATUSES:
        await _rights_changed_note(bot, chat.id, gw.missing_rights(old), missing)
    else:
        await _post_activation(bot, chat, settings, missing)
        if pool is not None and owner_id > 0:
            await _owner_note(bot, pool, chat, owner_id, missing)


async def _is_platform_user(pool: asyncpg.Pool, user_id: int) -> bool:
    """Человек сам запускал бота. Аккаунты, которыми бота повышают программно
    (массовый инвайт), сюда не попадают — им в личку писать незачем."""
    try:
        return bool(await pool.fetchval(
            "SELECT 1 FROM platform_users WHERE user_id=$1", int(user_id)))
    except Exception:
        log_exc_swallow(log, "guard: проверка владельца")
        return False


async def _owner_note(bot: Bot, pool: asyncpg.Pool, chat, owner_id: int,
                      missing: list[str]) -> None:
    """Личка тому, кто сделал бота админом: что работает и пульт этого чата."""
    if not await _is_platform_user(pool, owner_id):
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="⚙️ Настроить защиту", callback_data=GuardCb(action="view", chat_id=chat.id))
    kb.button(text="🛡 Строгая защита", callback_data=GuardCb(action="ppre", chat_id=chat.id,
                                                             key="strict"))
    url = await _rights_url(bot) if missing else ""
    if url:
        kb.button(text="🔑 Выдать права", url=url)
    kb.button(text="📋 Все мои чаты", callback_data=GuardCb(action="menu"))
    kb.adjust(1, 1, *([1] if url else []), 1)
    try:
        await bot.send_message(owner_id, gw.owner_note(chat.title or "", missing),
                               parse_mode=None, reply_markup=kb.as_markup())
    except Exception:
        # Человек мог заблокировать бота — пост в чате всё равно ушёл.
        log_exc_swallow(log, "guard: личка владельцу после активации")


async def need_admin_hint(bot: Bot, chat) -> None:
    """Бота добавили обычным участником: просим права одной кнопкой."""
    kb = InlineKeyboardBuilder()
    url = await _rights_url(bot)
    if url:
        kb.button(text="🔑 Сделать меня админом", url=url)
    try:
        await bot.send_message(
            chat.id,
            "🛡 Спасибо, что добавили меня! Чтобы я убирал уведомления о входе и выходе "
            "и модерировал чат, сделайте меня <b>администратором</b> с правами "
            "«Удаление сообщений» и «Блокировка пользователей». Включусь сам, сразу.",
            parse_mode="HTML", reply_markup=kb.as_markup() if url else None)
    except Exception:
        log_exc_swallow(log, "guard: need-admin hint")


async def on_channel_without_post(bot: Bot, chat, old, new, owner_id: int) -> None:
    """Бот админ канала, но публиковать не может (иначе — channel_checkup).

    В канал не пишем: служебный текст увидят все подписчики. Владельцу — что
    не хватает и кнопка, по которой Telegram сразу предложит выдать право.
    Правка прав уже подключённого канала без изменений не повторяет сообщение."""
    if owner_id <= 0:
        return
    can_invite = bool(getattr(new, "can_invite_users", False))
    if getattr(old, "status", "") in _ADMIN_STATUSES and \
            bool(getattr(old, "can_invite_users", False)) == can_invite and \
            not getattr(old, "can_post_messages", False):
        return
    from services import va_bot_door
    kb = InlineKeyboardBuilder()
    try:
        me = await bot.get_me()
        if me.username:
            kb.button(text="✍️ Выдать право публиковать", url=va_bot_door.add_url(me.username))
    except Exception:
        log_exc_swallow(log, "guard: ссылка на права канала")
    try:
        await bot.send_message(owner_id, gw.channel_note(chat.title or "", can_post=False,
                                                         can_invite=can_invite),
                               parse_mode=None, reply_markup=kb.as_markup())
    except Exception:
        log_exc_swallow(log, "guard: channel connected DM")


def channel_actions(chat, channel_id: int):
    """Кнопки лички владельцу канала, куда бот добавлен с правом публиковать."""
    kb = InlineKeyboardBuilder()
    kb.button(text="🧠 Веди канал сам", callback_data=CheckupCb(action="lead", id=channel_id))
    if getattr(chat, "username", None):
        kb.button(text="🔎 Разбор и 3 поста", callback_data=CheckupCb(action="scan", id=channel_id))
    kb.button(text="🔔 Слать сюда уведомления", callback_data=f"nroute:here:{int(chat.id)}")
    kb.adjust(1)
    return kb.as_markup()


@contextlib.asynccontextmanager
async def _main_bot_tg(bot: Bot):
    """Обёртка Bot API токена основного бота (та же, что публикует посты ИИ).
    Тесты подменяют её заглушкой."""
    import aiohttp
    from services.community_builder import BotApiTelegram
    async with aiohttp.ClientSession() as session:
        yield BotApiTelegram(session, bot.token)


def _pack(chat_id: int) -> gw.PackFn:
    return lambda action, key: GuardCb(action=action, chat_id=chat_id, key=key).pack()


async def _rights_url(bot: Bot) -> str:
    """Deeplink «выдать боту права админа» с нужным набором прав."""
    try:
        me = await bot.get_me()
    except Exception:
        return ""
    return f"https://t.me/{me.username}?startgroup=guard&admin={_WANT_RIGHTS}" if me.username else ""


async def _activation_post(bot: Bot, chat, settings: dict, missing: list[str]):
    url = await _rights_url(bot) if missing else ""
    return gw.build_post(chat.title or "", settings, missing, pack=_pack(chat.id), rights_url=url)


async def _post_activation(bot: Bot, chat, settings: dict, missing: list[str]) -> None:
    """Один оформленный пост в чат при выдаче админки."""
    try:
        post = await _activation_post(bot, chat, settings, missing)
        async with _main_bot_tg(bot) as tg:
            await gw.send(tg, chat.id, post)
    except Exception:
        log_exc_swallow(log, "guard: activation message")


def _rights_note_text(missing: list[str]) -> str:
    if missing:
        return ("⚠️ <b>Не хватает прав:</b> " + html.escape(", ".join(missing)) + ". "
                "Без них часть защиты не сработает. Выдайте их кнопкой ниже или "
                "в настройках администраторов.")
    return "✅ Права на месте — модерация работает полностью."


async def _rights_note_kb(bot: Bot, chat_id: int, missing: list[str]):
    if not missing:
        return None
    kb = InlineKeyboardBuilder()
    url = await _rights_url(bot)
    if url:
        kb.button(text="🔑 Выдать права", url=url)
    kb.button(text="🔄 Проверить права", callback_data=GuardCb(action="nrights", chat_id=chat_id))
    kb.adjust(2)
    return kb.as_markup()


async def _rights_changed_note(bot: Bot, chat_id: int, before: list[str], after: list[str]) -> None:
    """Права бота поменялись, а он уже админ: пишем, только если это что-то меняет."""
    if before == after:
        return
    try:
        await bot.send_message(chat_id, _rights_note_text(after), parse_mode="HTML",
                               reply_markup=await _rights_note_kb(bot, chat_id, after))
    except Exception:
        log_exc_swallow(log, "guard: rights note")


async def _welcome_press_ok(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                            pool: asyncpg.Pool) -> bool:
    """Кнопку поста жмёт админ этого же чата, а чат под охраной."""
    msg = callback.message
    chat_id = callback_data.chat_id
    if msg is None or getattr(getattr(msg, "chat", None), "id", None) != chat_id:
        await callback.answer("⚠️ Кнопка устарела.", show_alert=True)
        return False
    if not await _is_chat_admin(bot, chat_id, callback.from_user.id):
        await callback.answer("⛔️ Эти кнопки только для админов чата. "
                              "Попросите администратора включить нужную защиту.", show_alert=True)
        return False
    if not await cg.is_guarded(pool, chat_id):
        await callback.answer("⚠️ Модерация в этом чате не активна: выдайте боту права администратора.",
                              show_alert=True)
        return False
    return True


async def _bot_missing_rights(bot: Bot, chat_id: int) -> list[str]:
    try:
        me = await bot.get_chat_member(chat_id, bot.id)
    except Exception:
        return []
    return gw.missing_rights(me)


async def _redraw_activation(bot: Bot, callback: CallbackQuery, settings: dict,
                             missing: list[str]) -> None:
    """Перерисовать пост с новым состоянием кнопок."""
    msg = callback.message
    try:
        post = await _activation_post(bot, msg.chat, settings, missing)
        async with _main_bot_tg(bot) as tg:
            await gw.edit(tg, msg.chat.id, msg.message_id, post, rich=not getattr(msg, "text", None))
    except Exception:
        log_exc_swallow(log, "guard: activation redraw")


@router.callback_query(GuardCb.filter(F.action == "wset"))
async def cb_welcome_toggle(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                            pool: asyncpg.Pool) -> None:
    """Кнопка-тумблер поста активации: сохранить настройку и перерисовать пост."""
    if not await _welcome_press_ok(callback, callback_data, bot, pool):
        return
    chat_id = callback_data.chat_id
    try:
        settings, on = await gw.apply_toggle(pool, chat_id, callback_data.key)
    except ValueError:
        await callback.answer("⚠️ Кнопка устарела. Откройте /guard.", show_alert=True)
        return
    missing = await _bot_missing_rights(bot, chat_id)
    await callback.answer(gw.toggle_toast(callback_data.key, on, missing))
    await _redraw_activation(bot, callback, settings, missing)


@router.callback_query(GuardCb.filter(F.action == "wrights"))
async def cb_welcome_rights(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                            pool: asyncpg.Pool) -> None:
    """«Проверить права»: перечитать права бота и убрать предупреждение, если их выдали."""
    if not await _welcome_press_ok(callback, callback_data, bot, pool):
        return
    missing = await _bot_missing_rights(bot, callback_data.chat_id)
    guard = await cg.get_chat(pool, callback_data.chat_id)
    await callback.answer("✅ Все права на месте" if not missing
                          else "Пока не хватает: " + ", ".join(missing), show_alert=bool(missing))
    await _redraw_activation(bot, callback, guard["settings"] if guard else cg.DEFAULT_SETTINGS, missing)


@router.callback_query(GuardCb.filter(F.action == "wpanel"))
async def cb_welcome_panel(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                           pool: asyncpg.Pool) -> None:
    """«Все настройки»: панель /guard ответом на пост — без набора команды."""
    if not await _welcome_press_ok(callback, callback_data, bot, pool):
        return
    guard = await cg.get_chat(pool, callback_data.chat_id)
    s = guard["settings"] if guard else cg.DEFAULT_SETTINGS
    await callback.answer()
    try:
        await bot.send_message(callback_data.chat_id, _panel_text(s), parse_mode="HTML",
                               reply_markup=_panel_kb(callback_data.chat_id, s),
                               reply_to_message_id=callback.message.message_id)
    except Exception:
        log_exc_swallow(log, "guard: panel from activation post")



@router.callback_query(GuardCb.filter(F.action == "wpre"))
async def cb_welcome_preset(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                            pool: asyncpg.Pool) -> None:
    """Пресет защиты из поста: одно нажатие вместо пяти тумблеров."""
    if not await _welcome_press_ok(callback, callback_data, bot, pool):
        return
    try:
        settings = await gw.apply_preset(pool, callback_data.chat_id, callback_data.key)
    except ValueError:
        await callback.answer("⚠️ Кнопка устарела. Откройте /guard.", show_alert=True)
        return
    missing = await _bot_missing_rights(bot, callback_data.chat_id)
    await callback.answer(gw.preset_toast(callback_data.key, missing),
                          show_alert=bool(missing) and callback_data.key == "strict")
    await _redraw_activation(bot, callback, settings, missing)


@router.callback_query(GuardCb.filter(F.action == "nrights"))
async def cb_note_rights(callback: CallbackQuery, callback_data: GuardCb, bot: Bot) -> None:
    """«Проверить права» под заметкой о правах: перечитать и обновить заметку."""
    chat_id = callback_data.chat_id
    msg = callback.message
    if msg is None or getattr(getattr(msg, "chat", None), "id", None) != chat_id:
        await callback.answer("⚠️ Кнопка устарела.", show_alert=True)
        return
    if not await _is_chat_admin(bot, chat_id, callback.from_user.id):
        await callback.answer("⛔️ Проверять права могут только админы чата.", show_alert=True)
        return
    missing = await _bot_missing_rights(bot, chat_id)
    await callback.answer("✅ Все права на месте" if not missing
                          else "Пока не хватает: " + ", ".join(missing), show_alert=bool(missing))
    try:
        await msg.edit_text(_rights_note_text(missing), parse_mode="HTML",
                            reply_markup=await _rights_note_kb(bot, chat_id, missing))
    except Exception:
        log_exc_swallow(log, "guard: rights note redraw")


# ── Пульт чата в личке владельца ─────────────────────────────────────────────

def _private_kb(chat_id: int, settings: dict, *, active: bool, missing: list[str] | None,
                rights_url: str) -> InlineKeyboardMarkup:
    def cb(action: str, key: str = "") -> str:
        return GuardCb(action=action, chat_id=chat_id, key=key).pack()

    current = gw.preset_of(settings)
    rows = [[InlineKeyboardButton(text=gw.preset_label(k, settings), callback_data=cb("ppre", k),
                                  style="success" if current == k else None)
             for k in gw.PRESETS]]
    toggles = [InlineKeyboardButton(
        text=f"{'✅' if gw.is_on(settings, k) else emoji} {label}", callback_data=cb("pset", k))
        for k, (emoji, label) in gw.TOGGLES.items()]
    rows += [toggles[i:i + 2] for i in range(0, len(toggles), 2)]
    if missing:
        fix = [InlineKeyboardButton(text="🔄 Проверить права", callback_data=cb("view"))]
        if rights_url:
            fix.insert(0, InlineKeyboardButton(text="🔑 Выдать права", url=rights_url))
        rows.append(fix)
    rows += [
        [InlineKeyboardButton(text="⚙️ Тонкие настройки", callback_data=cb("pfine")),
         InlineKeyboardButton(text="✏️ Приветствие", callback_data=cb("pwel"))],
        [InlineKeyboardButton(text="🤬 Стоп-слова", callback_data=cb("pstop")),
         InlineKeyboardButton(text="📋 Предупреждения", callback_data=cb("pwarn"))],
    ]
    if active:
        rows.append([InlineKeyboardButton(text="🔗 Ссылка-приглашение", callback_data=cb("plink"))])
    rows.append([InlineKeyboardButton(text="◀️ Все мои чаты",
                                      callback_data=GuardCb(action="menu").pack())])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _private_chat(callback: CallbackQuery, chat_id: int, pool: asyncpg.Pool) -> dict | None:
    """Чат владельца из базы — или вежливый отказ (чужой и несуществующий неотличимы)."""
    c = await cg.get_chat(pool, chat_id)
    if not c or int(c.get("owner_id") or 0) != callback.from_user.id:
        await callback.answer("Чат не найден среди ваших. Откройте список заново.", show_alert=True)
        return None
    return c


async def _render_private(callback: CallbackQuery, bot: Bot, c: dict) -> None:
    active = bool(c.get("is_active"))
    missing = await _bot_missing_rights(bot, c["chat_id"]) if active else None
    url = await _rights_url(bot) if missing else ""
    text = gw.private_panel_text(c.get("title") or "", c["settings"], active=active,
                                 missing=missing)
    try:
        await callback.message.edit_text(
            text, parse_mode=None,
            reply_markup=_private_kb(c["chat_id"], c["settings"], active=active,
                                     missing=missing, rights_url=url))
    except Exception as exc:
        if "not modified" not in str(exc).lower():
            log_exc_swallow(log, "guard: пульт чата в личке")


@router.callback_query(GuardCb.filter(F.action == "view"))
async def cb_private_view(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                          pool: asyncpg.Pool) -> None:
    """Пульт чата в личке: все тумблеры и пресеты без захода в чат."""
    c = await _private_chat(callback, callback_data.chat_id, pool)
    if not c:
        return
    await callback.answer()
    await _render_private(callback, bot, c)


@router.callback_query(GuardCb.filter(F.action.in_({"pset", "ppre"})))
async def cb_private_change(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                            pool: asyncpg.Pool) -> None:
    """Тумблер или пресет из лички. Владелец должен оставаться админом чата:
    сняли с админки — из нашей лички тоже ничего не поменять."""
    chat_id = callback_data.chat_id
    c = await _private_chat(callback, chat_id, pool)
    if not c:
        return
    if not await _is_chat_admin(bot, chat_id, callback.from_user.id):
        await callback.answer("⛔️ Не вижу вас среди админов этого чата, а без этого настройки "
                              "не меняю. Если бота убрали из чата, добавьте его снова.",
                              show_alert=True)
        return
    try:
        if callback_data.action == "ppre":
            settings = await gw.apply_preset(pool, chat_id, callback_data.key)
        else:
            settings, on = await gw.apply_toggle(pool, chat_id, callback_data.key)
    except ValueError:
        await callback.answer("⚠️ Кнопка устарела. Откройте чат в списке заново.", show_alert=True)
        return
    missing = await _bot_missing_rights(bot, chat_id) if c.get("is_active") else []
    toast = (gw.preset_toast(callback_data.key, missing) if callback_data.action == "ppre"
             else gw.toggle_toast(callback_data.key, on, missing))
    await callback.answer(toast)
    c["settings"] = settings
    await _render_private(callback, bot, c)
