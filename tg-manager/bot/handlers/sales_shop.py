"""Магазин внутри Infragram (services/sales_shop): открыть свой и купить в чужом.

Продавец: /shop, /start sell или цель «Продавать» → @канал, прайс или его фото →
ссылка. Покупатель: /start s-<token> → витрина → «Заказать» → номер кнопкой. Пока
он в магазине, его реплики ведёт продавец-ИИ этого магазина. Решает сервис, здесь —
типы Telegram.
"""
from __future__ import annotations

import html
import io
import logging
import time
from typing import Any

import aiohttp
from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, LinkPreviewOptions, Message,
    ReplyKeyboardMarkup, ReplyKeyboardRemove, SwitchInlineQueryChosenChat,
)

from bot.utils import fresh_step
from bot.utils.op_helpers import cancel_kb, terminal_kb
from bot.utils.owner_error import owner_error
from services import sales_shop as shop_svc

router = Router(name="sales_shop")
log = logging.getLogger(__name__)

TALK_SEC = 12 * 3600
OWNER_TALK_SEC = 15 * 60      # хозяин смотрит свою витрину: дальше бот снова его
_exams: set[str] = set()      # чей экзамен идёт: второе нажатие не тратит модель ещё раз
NOT_COMMAND = ~F.text.startswith("/")
ASK_SOURCE = (
    "🏪 <b>Магазин за минуту</b>\n\nПришлите:\n"
    "• ссылку на свой открытый канал, например @moy_kanal;\n"
    "• прайс текстом, каждая строка — название и цена.\n\n"
    "Распознавание фото сейчас недоступно.\n\nСоберу витрину и дам ссылку, по которой покупатели закажут прямо в Telegram. "
    "Свой бот не нужен.")
ASK_SOURCE_WITH_PHOTO = (
    "🏪 <b>Магазин за минуту</b>\n\nПришлите одно из трёх:\n"
    "• ссылку на свой открытый канал, например @moy_kanal;\n"
    "• прайс текстом, каждая строка — название и цена;\n"
    "• фото прайса.\n\nСоберу витрину и дам ссылку, по которой покупатели закажут прямо в Telegram. "
    "Свой бот не нужен.")


def ask_source_text() -> str:
    """Фото предлагаем, только пока модель его читает (решение владельца)."""
    return ASK_SOURCE_WITH_PHOTO if shop_svc.photo_import_open() else ASK_SOURCE


class ShopFSM(StatesGroup):
    source = State()    # ждём канал, прайс или фото
    edit = State()      # ждём строки «название — цена»
    talk = State()      # покупатель в магазине


def _user(u) -> dict:
    return {"id": u.id, "username": u.username, "first_name": u.first_name, "last_name": u.last_name}


def _kb(rows: list) -> InlineKeyboardMarkup:
    def one(b: dict) -> InlineKeyboardButton:
        if b.get("share"):
            return InlineKeyboardButton(text=b["text"], switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
                query=b["share"], allow_user_chats=True, allow_group_chats=True, allow_channel_chats=True))
        return InlineKeyboardButton(text=b["text"][:64], callback_data=b["callback"])
    return InlineKeyboardMarkup(inline_keyboard=[[one(b) for b in row] for row in rows])


async def _in_talk(message: Message, state: FSMContext) -> Any:
    """Покупатель ещё в магазине: {shop_data}. Срок вышел — бот снова обычный."""
    if message.chat.type != "private" or await state.get_state() != ShopFSM.talk.state:
        return False
    data = await state.get_data()
    if float(data.get("until") or 0) < time.time():
        await state.clear()
        return False
    return {"token": str(data.get("shop") or "")}


async def _staff_note(message: Message, pool=None) -> Any:
    """Продавец ответил на уведомление о клиенте магазина."""
    if pool is None or message.chat.type != "private" or not message.reply_to_message:
        return False
    note = await shop_svc.note_target(pool, message.from_user.id, message.reply_to_message.message_id)
    return {"note": note} if note else False


@router.message(F.reply_to_message, F.text, NOT_COMMAND, _staff_note)
async def on_staff_reply(message: Message, bot: Bot, note: dict, pool=None) -> None:
    from services import sales_desk
    if not await sales_desk.can_act(pool, message.from_user.id, note["bot_id"]):
        await message.reply("Этот магазин больше не ваш, поэтому ответ не отправлен.", reply_markup=cancel_kb())
        return
    async with aiohttp.ClientSession() as http:
        why = await sales_desk.deliver_staff_text(pool, http, bot, note["owner_id"], note["bot_id"],
                                                  note["customer_chat_id"], message.text)
    await message.reply(why or "✅ Отправлено покупателю")


# ── Продавец ─────────────────────────────────────────────────────────────────

async def ask_source(message: Message, state: FSMContext) -> None:
    await state.set_state(ShopFSM.source)
    await fresh_step.mark(state)
    await message.answer(ask_source_text(), parse_mode="HTML", reply_markup=cancel_kb())


@router.message(Command("shop"), F.chat.type == "private")
@router.message(CommandStart(deep_link=True, magic=F.args == shop_svc.MAKE_START), F.chat.type == "private")
async def cmd_shop(message: Message, state: FSMContext, pool=None) -> None:
    await open_mine(message, message.from_user.id, state, pool)


async def open_mine(message: Message, uid: int, state: FSMContext, pool) -> None:
    mine = await shop_svc.of_owner(pool, uid) if pool is not None else []
    if not mine:
        await ask_source(message, state)
        return
    await state.clear()
    lines = [f"<b>{html.escape(s['title'])}</b>\nТоваров: {s['goods']} · открыли: {s['opens']} · заказов: {s['orders']}"
             for s in mine]
    rows = [[{"text": f"⚙️ {s['title'][:50]}", "callback": f"sh:m:{s['token']}"}] for s in mine]
    await message.answer("🏪 <b>Ваши магазины</b>\n\n" + "\n\n".join(lines), parse_mode="HTML",
                         reply_markup=_kb(rows + [[{"text": "➕ Открыть ещё один", "callback": "sh:new"}]]))


async def _ready(message: Message, pool, shop: dict) -> None:
    await message.answer(shop_svc.ready_text(shop, await shop_svc.goods(pool, shop)), parse_mode="HTML",
                         reply_markup=_kb(shop_svc.owner_buttons(shop)),
                         link_preview_options=LinkPreviewOptions(is_disabled=True))


@router.message(ShopFSM.source, NOT_COMMAND, fresh_step.fresh)
async def on_source(message: Message, bot: Bot, state: FSMContext, pool=None) -> None:
    uid, text = message.from_user.id, (message.text or message.caption or "").strip()
    fwd = getattr(getattr(message, "forward_origin", None), "chat", None)
    channel = shop_svc.channel_of(text) or (getattr(fwd, "username", None) if fwd else None)
    title = f"Магазин {message.from_user.first_name or ''}".strip()[:80]
    if not (channel or message.photo or text):
        await message.answer("Нужна ссылка на канал, прайс текстом или его фото." if shop_svc.photo_import_open()
                             else "Нужна ссылка на канал или прайс текстом.", reply_markup=cancel_kb())
        return
    wait = await message.answer("Собираю витрину…")
    try:
        if channel:
            shop = await shop_svc.from_channel(pool, uid, channel)
        elif message.photo:
            if not shop_svc.photo_import_open():
                shop_svc.reject_photo_import()
            buf = io.BytesIO()
            await bot.download(message.photo[-1], destination=buf)
            shop = await shop_svc.from_photo(pool, uid, buf.getvalue(), title)
        else:
            shop = await shop_svc.from_text(pool, uid, text, title)
    except shop_svc.ShopError as e:
        await wait.edit_text(f"⚠️ {owner_error(e)}", reply_markup=cancel_kb())
        return
    except Exception:
        log.warning("sales_shop: магазин не открыт")
        await wait.edit_text("⚠️ Не получилось открыть магазин. Попробуйте ещё раз чуть позже.", reply_markup=cancel_kb())
        return
    await state.clear()
    await _ready(message, pool, shop)


async def _own(callback: CallbackQuery, pool, token: str) -> dict | None:
    shop = await shop_svc.by_token(pool, token) if pool is not None else None
    if not shop or shop["owner_id"] != callback.from_user.id:
        await callback.answer("Это не ваш магазин", show_alert=True)
        return None
    return shop


@router.callback_query(F.data == "sh:new")
async def cb_new(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if callback.message:
        await ask_source(callback.message, state)


@router.callback_query(F.data == "sh:my")
async def cb_mine(callback: CallbackQuery, state: FSMContext, pool=None) -> None:
    await callback.answer()
    if callback.message:
        await open_mine(callback.message, callback.from_user.id, state, pool)


@router.callback_query(F.data.startswith("sh:m:"))
async def cb_manage(callback: CallbackQuery, pool=None) -> None:
    shop = await _own(callback, pool, callback.data[5:])
    if shop:
        await callback.answer()
        await _ready(callback.message, pool, shop)


@router.callback_query(F.data.startswith("sh:e:"))
async def cb_edit(callback: CallbackQuery, state: FSMContext, pool=None) -> None:
    shop = await _own(callback, pool, callback.data[5:])
    if not shop:
        return
    await callback.answer()
    await state.set_state(ShopFSM.edit)
    await state.update_data(shop=shop["token"])
    await fresh_step.mark(state)
    await callback.message.answer(
        "Пришлите строки «название — цена». Товар с таким названием получит новую цену, остальные добавятся.",
        reply_markup=cancel_kb())


@router.message(ShopFSM.edit, F.text, NOT_COMMAND, fresh_step.fresh)
async def on_edit(message: Message, state: FSMContext, pool=None) -> None:
    shop = await shop_svc.by_token(pool, str((await state.get_data()).get("shop") or ""))
    if not shop or shop["owner_id"] != message.from_user.id:
        await state.clear()
        await message.answer("Магазин не найден. Откройте /shop.", reply_markup=terminal_kb())
        return
    try:
        res = await shop_svc.add_goods(pool, shop, message.text)
    except ValueError as e:
        await message.answer(f"⚠️ {owner_error(e)}", reply_markup=cancel_kb())
        return
    await state.clear()
    await message.answer(f"✅ Добавлено: {int(res['added'])}, новая цена: {int(res['updated'])}.",
                         reply_markup=_kb(shop_svc.owner_buttons(shop)))


@router.message(StateFilter(ShopFSM.source, ShopFSM.edit), NOT_COMMAND, fresh_step.stale)
async def on_stale_step(message: Message, state: FSMContext) -> None:
    """Шаг магазина брошен давно: сообщение уже не ответ ему (bot/utils/fresh_step)."""
    from bot.handlers import inbox_choice
    await inbox_choice.after_stale_step(message, state)


async def open_shop(message: Message, pool, uid: int, *, channel: str = "", text: str = "",
                    title: str = "") -> None:
    """Открыть магазин по каналу или прайсу из выбора действий (bot/handlers/inbox_choice)."""
    wait = await message.answer("Собираю витрину…")
    try:
        shop = (await shop_svc.from_channel(pool, uid, channel) if channel
                else await shop_svc.from_text(pool, uid, text, title or "Магазин"))
    except shop_svc.ShopError as e:
        await wait.edit_text(f"⚠️ {owner_error(e)}", reply_markup=cancel_kb())
        return
    except Exception:
        log.warning("sales_shop: магазин не открыт")
        await wait.edit_text("⚠️ Не получилось открыть магазин. Попробуйте ещё раз чуть позже.", reply_markup=cancel_kb())
        return
    await _ready(message, pool, shop)


@router.callback_query(F.data.startswith("sh:l:"))
async def cb_list(callback: CallbackQuery, pool=None) -> None:
    """«Убрать лишнее»: нажатие прячет товар, второе возвращает."""
    from services import bot_sales_persona as bsp
    parts = callback.data.split(":")
    shop = await _own(callback, pool, parts[2])
    if not shop:
        return
    page = int(parts[3]) if parts[3].isdigit() else 0
    if len(parts) > 4 and parts[4].isdigit():
        await shop_svc.toggle(pool, shop, int(parts[4]))
    items = (await bsp.list_products(pool, shop["persona_id"]))[::-1]
    size = 20
    rows = [[{"text": ("✅ " if p["is_active"] else "🚫 ") + p["name"][:50],
              "callback": f"sh:l:{shop['token']}:{page}:{p['id']}"}] for p in items[page * size:(page + 1) * size]]
    nav = ([{"text": "‹", "callback": f"sh:l:{shop['token']}:{page - 1}"}] if page else []) + (
        [{"text": "›", "callback": f"sh:l:{shop['token']}:{page + 1}"}] if len(items) > (page + 1) * size else [])
    rows += [nav] if nav else []
    rows.append([{"text": "← К магазину", "callback": f"sh:m:{shop['token']}"}])
    await callback.answer()
    text = "Нажмите на товар, чтобы убрать его с витрины или вернуть."
    if len(parts) > 4 or page or callback.message.text == text:
        await callback.message.edit_text(text, reply_markup=_kb(rows))
    else:
        await callback.message.answer(text, reply_markup=_kb(rows))


@router.callback_query(F.data == "sh:quiet")
async def cb_quiet(callback: CallbackQuery, pool=None) -> None:
    from services import sales_evening
    await sales_evening.mute(pool, callback.from_user.id)
    await callback.answer("Больше не присылаю. Цифры всегда есть в /shop", show_alert=True)


@router.callback_query(F.data.startswith("sh:t:"))
async def cb_hard_buyer(callback: CallbackQuery, pool=None) -> None:
    """Экзамен продавца: sh:t:<token>[:<что исправить>] (services/sales_crash)."""
    from services import sales_crash
    _, _, token, *rest = callback.data.split(":")
    shop = await _own(callback, pool, token)
    if not shop:
        return
    if shop["token"] in _exams:
        await callback.answer("Проверка уже идёт")
        return
    await callback.answer()
    _exams.add(shop["token"])
    try:
        fixed = await sales_crash.repair(pool, shop["persona"], int(rest[0])) if rest and rest[0].isdigit() and len(rest[0]) < 4 else 0
        wait = await callback.message.answer((f"Исправлено: {fixed}. " if fixed else "") + "Играю придирчивого покупателя, до минуты…")
        res = await sales_crash.run(pool, (await shop_svc.by_token(pool, token))["persona"])
        bits = sales_crash.mask(res["results"])
        rows = [[{"text": "🛠 Исправить и проверить снова", "callback": f"sh:t:{token}:{bits}"}]] if bits and not fixed else []
        await wait.edit_text(sales_crash.story(res), parse_mode="HTML",
                             reply_markup=_kb(rows + [[{"text": "← К магазину", "callback": f"sh:m:{token}"}]]))
    finally:
        _exams.discard(shop["token"])


# ── Покупатель ───────────────────────────────────────────────────────────────

async def _enter(state: FSMContext, shop: dict, user_id: int) -> None:
    await state.set_state(ShopFSM.talk)
    await state.set_data({"shop": shop["token"], "until": time.time() + (
        OWNER_TALK_SEC if shop["owner_id"] == user_id else TALK_SEC)})


async def _front(shop: dict, pool, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    text, rows = shop_svc.front(shop, await shop_svc.goods(pool, shop), page)
    return text, _kb(rows)


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(shop_svc.START)), F.chat.type == "private")
async def on_open(message: Message, command: CommandObject, state: FSMContext, pool=None) -> None:
    shop = await shop_svc.by_token(pool, (command.args or "")[len(shop_svc.START):]) if pool is not None else None
    if not shop or not shop["persona"]["is_active"]:
        await message.answer("Этот магазин закрыт.")
        return
    await _enter(state, shop, message.from_user.id)
    if shop["owner_id"] != message.from_user.id:
        await shop_svc.seen(pool, shop)
    text, kb = await _front(shop, pool)
    await message.answer(text, parse_mode="HTML", reply_markup=kb, link_preview_options=LinkPreviewOptions(is_disabled=True))


async def _tell(message: Message, res: dict | None, shop: dict) -> None:
    """Ответ покупателю с тем, что нужно нажать дальше."""
    from services.bot_sales_persona import to_telegram_html
    if not res or not res.get("reply"):
        return
    text = to_telegram_html(res["reply"])
    if res.get("ask_phone"):
        kb: Any = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=True, keyboard=[
            [KeyboardButton(text="📱 Отправить мой номер", request_contact=True)]])
    elif res.get("ask_confirm"):
        kb = _kb([[{"text": "✅ Оформить", "callback": f"sh:k:{shop['token']}"}],
                  [{"text": "Добавить ещё", "callback": f"sh:f:{shop['token']}:0"}]])
    elif res.get("order_confirmed"):
        kb = ReplyKeyboardRemove()
    else:
        kb = _kb([[{"text": "🛍 Витрина", "callback": f"sh:f:{shop['token']}:0"}]])
    await message.answer(text, parse_mode="HTML", reply_markup=kb, link_preview_options=LinkPreviewOptions(is_disabled=True))


async def _after(pool, shop: dict, user: dict, text: str, res: dict | None) -> None:
    if res:
        async with aiohttp.ClientSession() as http:
            await shop_svc.after(pool, http, shop, user, text, res)


async def _buy(callback: CallbackQuery, state: FSMContext, pool, shop: dict, pid: int, variant: int | None) -> None:
    await _enter(state, shop, callback.from_user.id)
    res = await shop_svc.buy(pool, shop, _user(callback.from_user), pid, variant)
    if res is None:
        await callback.answer("Этот товар уже не продаётся", show_alert=True)
        return
    await callback.answer()
    await _tell(callback.message, res, shop)


@router.callback_query(F.data.startswith("sp:buy:"))
async def on_photo_match(callback: CallbackQuery, state: FSMContext, pool=None) -> None:
    """Товар, узнанный на фото покупателя (services/sales_senses)."""
    raw = callback.data[len("sp:buy:"):]
    shop = await shop_svc.of_product(pool, int(raw)) if pool is not None and raw.isdigit() else None
    if shop and callback.message:
        await _buy(callback, state, pool, shop, int(raw), None)
    else:
        await callback.answer("Этот товар уже не продаётся", show_alert=True)


@router.callback_query(F.data.startswith("sh:"))
async def on_shop_button(callback: CallbackQuery, state: FSMContext, pool=None) -> None:
    _, action, token, *args = [*(callback.data or "").split(":"), "", ""][:6]
    nums = [int(a) if a.isdecimal() and a.isascii() and len(a) < 19 else None for a in args]
    shop = await shop_svc.by_token(pool, token) if pool is not None else None
    msg = callback.message
    if not shop or not shop["persona"]["is_active"] or msg is None:
        await callback.answer("Этот магазин закрыт", show_alert=True)
        return
    user = _user(callback.from_user)
    if action == "b" and nums[0] is not None:
        await _buy(callback, state, pool, shop, nums[0], nums[1])
        return
    await _enter(state, shop, user["id"])
    text, kb, preview = "", None, LinkPreviewOptions(is_disabled=True)
    if action == "p" and nums[0] is not None:
        p = await shop_svc.item(pool, shop, nums[0])
        if not p:
            await callback.answer("Этот товар уже не продаётся", show_alert=True)
            return
        text, rows = shop_svc.product_view(shop, p)
        kb = _kb(rows)
        # Фото товара: своё фото владельца первым, иначе — из поста канала.
        photo = p.get("photo") or (f"https://t.me/{p['post']}" if p["post"] else "")
        if photo:
            preview = LinkPreviewOptions(url=photo, prefer_large_media=True, show_above_text=True)
    elif action == "o":
        text, again = await shop_svc.orders_text(pool, shop, user["id"])
        kb = _kb(([[{"text": "🔁 Повторить последний", "callback": f"sh:r:{token}"}]] if again else [])
                 + [[{"text": "← Витрина", "callback": f"sh:f:{token}:0"}]])
    elif action == "k":
        await callback.answer()
        await msg.edit_reply_markup(reply_markup=None)
        res = await shop_svc.confirm(pool, shop, user)
        await _tell(msg, res, shop)
        await _after(pool, shop, user, "", res)
        return
    elif action == "r":
        await callback.answer()
        res = await shop_svc.repeat(pool, shop, user)
        await _tell(msg, res, shop)
        return
    elif action == "h":
        await callback.answer()
        async with aiohttp.ClientSession() as http:
            await msg.answer(html.escape(await shop_svc.call_human(pool, http, shop, user)))
        return
    else:
        text, kb = await _front(shop, pool, nums[0] or 0)
    await callback.answer()
    try:
        await msg.edit_text(text, parse_mode="HTML", reply_markup=kb, link_preview_options=preview)
    except Exception:
        log.debug("sales_shop: витрина не изменилась", exc_info=True)


@router.message(StateFilter(ShopFSM.talk), NOT_COMMAND, _in_talk)
async def on_talk(message: Message, bot: Bot, state: FSMContext, token: str, pool=None) -> None:
    shop = await shop_svc.by_token(pool, token) if pool is not None else None
    if not shop or not shop["persona"]["is_active"]:
        await state.clear()
        await message.answer("Этот магазин закрыт.", reply_markup=terminal_kb())
        return
    user, text = _user(message.from_user), (message.text or "").strip()
    if not text:
        from aiogram.utils.serialization import deserialize_telegram_object_to_python
        from services import sales_desk, sales_media
        async with aiohttp.ClientSession() as http:
            text = await sales_media.intake(
                pool, http, sales_desk._main_token() or "", shop["bot_id"], shop["owner_id"], user["id"],
                deserialize_telegram_object_to_python(message), {"first_name": shop["title"]})
        if not text:
            return
    try:
        await bot.send_chat_action(message.chat.id, "typing")
    except Exception:
        log.debug("sales_shop: «печатает» не показано", exc_info=True)
    res = await shop_svc.say(pool, shop, user, text)
    await _tell(message, res, shop)
    await _after(pool, shop, user, text, res)
