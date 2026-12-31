"""Пульт «Модератора чатов» в личке: всё, что раньше требовало команд в группе.

Из пульта чата (chat_guard_activation: тумблеры и пресеты) открываются:
  • «⚙️ Тонкие настройки» — порог и вид наказания, мьют, капча, флуд, часы и
    пояс ночного режима, срок жизни приветствия, ограничение новичков,
    пересылки, реакция на стоп-слово: одна кнопка — следующее значение;
  • «✏️ Приветствие» — свой текст сообщением, стандартный или выключить;
  • «🤬 Стоп-слова» — добавить списком через запятую, очистить;
  • «🔗 Ссылка-приглашение» — новая ссылка в чат от бота;
  • «📋 Предупреждения» — у кого они есть, снять одной кнопкой.

Смотреть может только владелец чата, менять — владелец, который всё ещё админ
чата (тот же замок, что у тумблеров пульта). Логика значений и тексты —
services/guard_remote.py.
"""
from __future__ import annotations

import logging
from urllib.parse import quote

import asyncpg
from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.callbacks import GuardCb
from bot.handlers.chat_guard import _is_chat_admin
from bot.handlers.chat_guard_activation import _private_chat
from bot.utils.op_helpers import terminal_kb
from bot.utils.owner_error import owner_error
from services import chat_guard as cg
from services import guard_remote as gr
from services import guard_welcome as gw
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)
router = Router()

_WARN_PAGE = 8


class GuardRemoteFSM(StatesGroup):
    welcome = State()
    stopwords = State()


def _cb(action: str, chat_id: int, key: str = "") -> str:
    return GuardCb(action=action, chat_id=chat_id, key=key).pack()


def _btn(text: str, action: str, chat_id: int, key: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=_cb(action, chat_id, key))


def _back(chat_id: int) -> list[InlineKeyboardButton]:
    return [_btn("◀️ К пульту чата", "view", chat_id)]


def _title(c: dict) -> str:
    return str(c.get("title") or "").strip()


async def _may_change(callback: CallbackQuery, bot: Bot, chat_id: int) -> bool:
    if await _is_chat_admin(bot, chat_id, callback.from_user.id):
        return True
    await callback.answer("⛔️ Не вижу вас среди админов этого чата, а без этого настройки "
                          "не меняю. Если бота убрали из чата, добавьте его снова.",
                          show_alert=True)
    return False


async def _show(callback: CallbackQuery, text: str, rows: list[list[InlineKeyboardButton]]) -> None:
    try:
        await callback.message.edit_text(text, parse_mode=None,
                                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    except Exception as exc:
        if "not modified" not in str(exc).lower():
            log_exc_swallow(log, "guard remote: экран пульта")


# ── Тонкие настройки ─────────────────────────────────────────────────────────

def fine_rows(chat_id: int, settings: dict) -> list[list[InlineKeyboardButton]]:
    rows = [[_btn(gr.label(settings, key), "pcyc", chat_id, key)] for key in gr.CYCLES]
    rows.append(_back(chat_id))
    return rows


def _fine_text(c: dict) -> str:
    title = f"«{_title(c)}»" if _title(c) else "чата"
    return (f"⚙️ Тонкие настройки {title}\n\n"
            "Каждая кнопка показывает, что стоит сейчас. Нажатие ставит следующее значение "
            "и сразу действует в чате. Точное число можно задать в мини-аппе.")


@router.callback_query(GuardCb.filter(F.action == "pfine"))
async def cb_fine(callback: CallbackQuery, callback_data: GuardCb, pool: asyncpg.Pool) -> None:
    c = await _private_chat(callback, callback_data.chat_id, pool)
    if not c:
        return
    await callback.answer()
    await _show(callback, _fine_text(c), fine_rows(c["chat_id"], c["settings"]))


@router.callback_query(GuardCb.filter(F.action == "pcyc"))
async def cb_cycle(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                   pool: asyncpg.Pool) -> None:
    chat_id = callback_data.chat_id
    c = await _private_chat(callback, chat_id, pool)
    if not c or not await _may_change(callback, bot, chat_id):
        return
    try:
        values = gr.next_values(c["settings"], callback_data.key)
    except ValueError:
        await callback.answer("⚠️ Кнопка устарела. Откройте пульт заново.", show_alert=True)
        return
    settings = await cg.set_settings(pool, chat_id, values)
    await callback.answer(gr.toast(settings, callback_data.key))
    c["settings"] = settings
    await _show(callback, _fine_text(c), fine_rows(chat_id, settings))


# ── Приветствие ──────────────────────────────────────────────────────────────

def welcome_rows(chat_id: int, settings: dict) -> list[list[InlineKeyboardButton]]:
    rows = [[_btn("✏️ Написать свой текст", "pwedit", chat_id)]]
    if settings.get("welcome_text") != gw.DEFAULT_WELCOME:
        rows.append([_btn("↩️ Стандартный текст", "pwdef", chat_id)])
    if settings.get("welcome_text"):
        rows.append([_btn("🚫 Выключить приветствие", "pwoff", chat_id)])
    rows.append(_back(chat_id))
    return rows


async def _welcome_screen(callback: CallbackQuery, c: dict) -> None:
    await _show(callback, gr.welcome_screen_text(_title(c), c["settings"]),
                welcome_rows(c["chat_id"], c["settings"]))


@router.callback_query(GuardCb.filter(F.action == "pwel"))
async def cb_welcome(callback: CallbackQuery, callback_data: GuardCb, pool: asyncpg.Pool,
                     state: FSMContext) -> None:
    await state.clear()
    c = await _private_chat(callback, callback_data.chat_id, pool)
    if not c:
        return
    await callback.answer()
    await _welcome_screen(callback, c)


@router.callback_query(GuardCb.filter(F.action.in_({"pwdef", "pwoff"})))
async def cb_welcome_set(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                         pool: asyncpg.Pool) -> None:
    chat_id = callback_data.chat_id
    c = await _private_chat(callback, chat_id, pool)
    if not c or not await _may_change(callback, bot, chat_id):
        return
    if callback_data.action == "pwoff":
        # Свой текст не теряется: «Приветствие» в посте вернёт его обратно.
        values = {"welcome_text": None, "welcome_saved": c["settings"].get("welcome_text")}
        note = "Приветствие выключено"
    else:
        values = {"welcome_text": gw.DEFAULT_WELCOME}
        note = "Стоит стандартное приветствие ✅"
    c["settings"] = await cg.set_settings(pool, chat_id, values)
    await callback.answer(note)
    await _welcome_screen(callback, c)


@router.callback_query(GuardCb.filter(F.action == "pwedit"))
async def cb_welcome_edit(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                          pool: asyncpg.Pool, state: FSMContext) -> None:
    chat_id = callback_data.chat_id
    c = await _private_chat(callback, chat_id, pool)
    if not c or not await _may_change(callback, bot, chat_id):
        return
    await callback.answer()
    await state.set_state(GuardRemoteFSM.welcome)
    await state.update_data(guard_chat_id=chat_id)
    await callback.message.answer(
        "Пришлите текст приветствия одним сообщением, до 1000 знаков.\n"
        "{name} заменю на имя новичка, {chat} — на название чата.\n\n"
        "Например: Привет, {name}! Правила в закрепе, рады вам в {chat}.",
        parse_mode=None, reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[_btn("✖️ Отмена", "pwel", chat_id)]]))


async def _input_target(message: Message, state: FSMContext, bot: Bot,
                        pool: asyncpg.Pool) -> dict | None:
    """Чат, для которого ждём ввод, — если человек всё ещё его владелец и админ."""
    data = await state.get_data()
    chat_id = int(data.get("guard_chat_id") or 0)
    c = await cg.get_chat(pool, chat_id) if chat_id else None
    if not c or int(c.get("owner_id") or 0) != message.from_user.id \
            or not await _is_chat_admin(bot, chat_id, message.from_user.id):
        await state.clear()
        await message.answer("Не получилось сохранить: чат не найден среди ваших или вы больше "
                             "не его админ. Откройте пульт заново.",
                             parse_mode=None, reply_markup=terminal_kb(
                                 back=GuardCb(action="menu"), back_text="📋 Мои чаты"))
        return None
    return c


@router.message(GuardRemoteFSM.welcome, F.chat.type == "private")
async def msg_welcome(message: Message, state: FSMContext, bot: Bot, pool: asyncpg.Pool) -> None:
    data = await state.get_data()
    chat_id = int(data.get("guard_chat_id") or 0)
    cancel = InlineKeyboardMarkup(inline_keyboard=[[_btn("✖️ Отмена", "pwel", chat_id)]])
    try:
        text = gr.clean_welcome(message.text or "")
    except ValueError as exc:
        await message.answer(owner_error(exc, html_escape=False) + "\nЧтобы выйти, нажмите «Отмена».",
                             parse_mode=None,
                             reply_markup=cancel)
        return
    c = await _input_target(message, state, bot, pool)
    if not c:
        return
    settings = await cg.set_settings(pool, chat_id, {"welcome_text": text})
    await state.clear()
    await message.answer("✅ Приветствие сохранено, новички увидят его со следующего входа.\n\n"
                         + gr.welcome_screen_text(_title(c), settings), parse_mode=None,
                         reply_markup=InlineKeyboardMarkup(
                             inline_keyboard=welcome_rows(chat_id, settings)))


# ── Стоп-слова ───────────────────────────────────────────────────────────────

def stopword_rows(chat_id: int, settings: dict) -> list[list[InlineKeyboardButton]]:
    rows = [[_btn("➕ Добавить слова", "pstadd", chat_id)]]
    if settings.get("stopwords"):
        rows.append([_btn("🗑 Очистить список", "pstclr", chat_id)])
    rows.append([_btn(gr.label(settings, "stopwords_action"), "pcyc", chat_id, "stopwords_action")])
    rows.append(_back(chat_id))
    return rows


@router.callback_query(GuardCb.filter(F.action == "pstop"))
async def cb_stopwords(callback: CallbackQuery, callback_data: GuardCb, pool: asyncpg.Pool,
                       state: FSMContext) -> None:
    await state.clear()
    c = await _private_chat(callback, callback_data.chat_id, pool)
    if not c:
        return
    await callback.answer()
    await _show(callback, gr.stopwords_screen_text(_title(c), c["settings"]),
                stopword_rows(c["chat_id"], c["settings"]))


@router.callback_query(GuardCb.filter(F.action == "pstadd"))
async def cb_stopwords_add(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                           pool: asyncpg.Pool, state: FSMContext) -> None:
    chat_id = callback_data.chat_id
    c = await _private_chat(callback, chat_id, pool)
    if not c or not await _may_change(callback, bot, chat_id):
        return
    await callback.answer()
    await state.set_state(GuardRemoteFSM.stopwords)
    await state.update_data(guard_chat_id=chat_id)
    await callback.message.answer(
        "Пришлите слова или фразы через запятую или каждое с новой строки.\n"
        "Например: казино, ставки, быстрый заработок",
        parse_mode=None, reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[_btn("✖️ Отмена", "pstop", chat_id)]]))


@router.message(GuardRemoteFSM.stopwords, F.chat.type == "private")
async def msg_stopwords(message: Message, state: FSMContext, bot: Bot, pool: asyncpg.Pool) -> None:
    data = await state.get_data()
    chat_id = int(data.get("guard_chat_id") or 0)
    try:
        words = gr.parse_stopwords(message.text or "")
    except ValueError as exc:
        await message.answer(owner_error(exc, html_escape=False) + "\nЧтобы выйти, нажмите «Отмена».",
                             parse_mode=None,
                             reply_markup=InlineKeyboardMarkup(
                                 inline_keyboard=[[_btn("✖️ Отмена", "pstop", chat_id)]]))
        return
    c = await _input_target(message, state, bot, pool)
    if not c:
        return
    merged, added = gr.merge_stopwords(c["settings"].get("stopwords"), words)
    settings = await cg.set_settings(pool, chat_id, {"stopwords": merged})
    await state.clear()
    head = (f"✅ Добавлено: {added}." if added else "Эти слова уже были в списке.")
    if added < len([w for w in words if w not in (c["settings"].get("stopwords") or [])]):
        head += f" Список полон: больше {gr.STOPWORDS_LIMIT} слов не держу."
    await message.answer(head + "\n\n" + gr.stopwords_screen_text(_title(c), settings),
                         parse_mode=None, reply_markup=InlineKeyboardMarkup(
                             inline_keyboard=stopword_rows(chat_id, settings)))


@router.callback_query(GuardCb.filter(F.action == "pstclr"))
async def cb_stopwords_clear_ask(callback: CallbackQuery, callback_data: GuardCb,
                                 pool: asyncpg.Pool) -> None:
    c = await _private_chat(callback, callback_data.chat_id, pool)
    if not c:
        return
    await callback.answer()
    n = len(c["settings"].get("stopwords") or [])
    await _show(callback, f"Удалить все стоп-слова ({n})? Вернуть их можно будет, только "
                          "добавив заново.",
                [[_btn("🗑 Да, удалить все", "pstclry", c["chat_id"])],
                 [_btn("◀️ Нет, назад", "pstop", c["chat_id"])]])


@router.callback_query(GuardCb.filter(F.action == "pstclry"))
async def cb_stopwords_clear(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                             pool: asyncpg.Pool) -> None:
    chat_id = callback_data.chat_id
    c = await _private_chat(callback, chat_id, pool)
    if not c or not await _may_change(callback, bot, chat_id):
        return
    c["settings"] = await cg.set_settings(pool, chat_id, {"stopwords": []})
    await callback.answer("Стоп-слова удалены")
    await _show(callback, gr.stopwords_screen_text(_title(c), c["settings"]),
                stopword_rows(chat_id, c["settings"]))


# ── Ссылка-приглашение ───────────────────────────────────────────────────────

@router.callback_query(GuardCb.filter(F.action == "plink"))
async def cb_invite_link(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                         pool: asyncpg.Pool) -> None:
    """Новая ссылка-приглашение от бота. Отдельная, с подписью: её видно в
    списке ссылок чата и можно отозвать, не трогая основную."""
    chat_id = callback_data.chat_id
    c = await _private_chat(callback, chat_id, pool)
    if not c or not await _may_change(callback, bot, chat_id):
        return
    try:
        link = await bot.create_chat_invite_link(chat_id, name="Infragram")
    except Exception:
        log_exc_swallow(log, "guard remote: ссылка-приглашение", chat_id=chat_id)
        await callback.answer("Не получилось создать ссылку. Дайте боту право "
                              "«Пригласительные ссылки» и нажмите ещё раз.", show_alert=True)
        return
    await callback.answer("Ссылка готова")
    url = link.invite_link
    title = _title(c)
    share = f"https://t.me/share/url?url={quote(url, safe='')}"
    await callback.message.answer(
        f"🔗 Ссылка-приглашение в {f'«{title}»' if title else 'чат'}:\n{url}\n\n"
        "Отозвать её можно в настройках чата → «Пригласительные ссылки» (подписана «Infragram»).",
        parse_mode=None, disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📤 Поделиться", url=share)], _back(chat_id)]))


# ── Предупреждения ───────────────────────────────────────────────────────────

async def _warnings_screen(callback: CallbackQuery, pool: asyncpg.Pool, c: dict) -> None:
    chat_id = c["chat_id"]
    rows_db = await cg.list_warnings(pool, chat_id, limit=_WARN_PAGE)
    total = await cg.count_warnings(pool, chat_id)
    rows = [[_btn(f"✖️ Снять у id {r['user_id']}", "pwrst", chat_id, str(r["user_id"]))]
            for r in rows_db]
    if c.get("is_active"):
        rows.append([_btn("🔎 Кого стоит проверить", "cleanup_preview", chat_id)])
    rows.append(_back(chat_id))
    await _show(callback, gr.warnings_screen_text(_title(c), rows_db, total), rows)


@router.callback_query(GuardCb.filter(F.action == "pwarn"))
async def cb_warnings(callback: CallbackQuery, callback_data: GuardCb, pool: asyncpg.Pool) -> None:
    c = await _private_chat(callback, callback_data.chat_id, pool)
    if not c:
        return
    await callback.answer()
    await _warnings_screen(callback, pool, c)


@router.callback_query(GuardCb.filter(F.action == "pwrst"))
async def cb_warning_reset(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                           pool: asyncpg.Pool) -> None:
    chat_id = callback_data.chat_id
    c = await _private_chat(callback, chat_id, pool)
    if not c or not await _may_change(callback, bot, chat_id):
        return
    try:
        uid = int(callback_data.key)
    except ValueError:
        await callback.answer("⚠️ Кнопка устарела.", show_alert=True)
        return
    await cg.reset_warnings(pool, chat_id, uid)
    await callback.answer("Предупреждения сняты")
    await _warnings_screen(callback, pool, c)
