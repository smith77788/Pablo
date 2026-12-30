"""«Проверь перед оплатой» и «Помоги выбрать» (services/pay_check): переслал объявление — получил ответ."""
from __future__ import annotations

import logging
import time
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message

from bot.utils import fresh_step
from bot.utils.op_helpers import cancel_kb
from services import pay_check as pc

router = Router(name="pay_check")
log = logging.getLogger(__name__)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
PAUSE_SEC = 2.0           # каждая проверка открывает страницы t.me
PER_DAY = 50
_seen: dict[int, tuple[float, int, int]] = {}      # кто → (последняя, день, сколько)
ASK = ("🛡 <b>Проверю продавца до того, как вы заплатите</b>\n\nПерешлите сюда объявление или пост из любого канала, "
       "контакт продавца либо пришлите его @имя. Скажу, что настораживает и что спросить.\n\n"
       "Выбираете из нескольких? Пересылайте по одному, потом сравню.")


class CheckFSM(StatesGroup):
    collect = State()


def _kb(rows: list) -> InlineKeyboardMarkup:
    def one(b: dict) -> InlineKeyboardButton:
        if b.get("copy"):
            return InlineKeyboardButton(text=b["text"], copy_text=CopyTextButton(text=b["copy"]))
        return InlineKeyboardButton(text=b["text"][:64], url=b.get("url"), callback_data=b.get("callback"))
    return InlineKeyboardMarkup(inline_keyboard=[[one(b) for b in row] for row in rows])


def seller_of(message: Message) -> dict:
    """Кто автор присланного. ЧИСТАЯ (по полям сообщения)."""
    if message.contact:
        c = message.contact
        return {"user_id": c.user_id, "who": " ".join(x for x in (c.first_name, c.last_name) if x)}
    origin = message.forward_origin
    if origin is None:
        return {}
    user = getattr(origin, "sender_user", None)
    if user is not None:
        return {"name": user.username or "", "user_id": user.id, "bot": user.is_bot, "who": user.full_name}
    chat = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)
    if chat is not None:
        return {"name": chat.username or "", "who": chat.title or ""}
    return {"hidden": True, "who": getattr(origin, "sender_user_name", "") or ""}


def _unasked(message: Message) -> Any:
    """Переслали чужое объявление, ничего не нажимая: похоже ли оно на объявление. В выборе
    действий (bot/handlers/inbox_choice) такая проверка стоит первой."""
    user = getattr(message.forward_origin, "sender_user", None)
    if user is not None and message.from_user and user.id == message.from_user.id:
        return False
    return pc.looks_like_offer(message.text or message.caption or "")


def _wait(uid: int) -> str:
    """Пусто — можно проверять, иначе что сказать."""
    now, day = time.time(), int(time.time() // 86400)
    last, was, n = _seen.get(uid, (0.0, day, 0))
    n = n if was == day else 0
    if n >= PER_DAY:
        return f"На сегодня хватит: {PER_DAY} проверок в день. Продолжим завтра."
    if now - last < PAUSE_SEC:
        return "Проверяю по одному. Пришлите это ещё раз через пару секунд."
    if len(_seen) > 5000:
        _seen.clear()
    _seen[uid] = (now, day, n + 1)
    return ""


async def _ask(message: Message, state: FSMContext) -> None:
    await state.set_state(CheckFSM.collect)
    await fresh_step.mark(state)
    await message.answer(ASK, parse_mode="HTML", reply_markup=cancel_kb())


@router.message(Command("check"), F.chat.type == "private")
@router.message(CommandStart(deep_link=True, magic=F.args == pc.START), F.chat.type == "private")
async def cmd_check(message: Message, state: FSMContext) -> None:
    await state.clear()
    await _ask(message, state)


@router.callback_query(F.data == f"{pc.CALLBACK_PREFIX}o")
async def cb_open(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if callback.message:
        await _ask(callback.message, state)


@router.callback_query(F.data == f"{pc.CALLBACK_PREFIX}c")
async def cb_compare(callback: CallbackQuery, state: FSMContext) -> None:
    offers = (await state.get_data()).get("offers") or []
    if len(offers) < 2 or callback.message is None:
        await callback.answer("Пришлите хотя бы два объявления", show_alert=True)
        return
    await callback.answer()
    await callback.message.answer(pc.compare(offers), parse_mode="HTML", link_preview_options=NO_PREVIEW,
                                  reply_markup=_kb([[{"text": "🆕 Начать заново", "callback": f"{pc.CALLBACK_PREFIX}n"}]]))


@router.callback_query(F.data == f"{pc.CALLBACK_PREFIX}n")
async def cb_again(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    if callback.message:
        await _ask(callback.message, state)


# Пересланное без шага теперь не проверяется само: бот спрашивает, что с ним
# сделать (bot/handlers/inbox_choice), и проверка — один из вариантов.
@router.message(CheckFSM.collect, F.chat.type == "private", ~F.text.startswith("/"), fresh_step.fresh)
async def on_offer(message: Message, state: FSMContext, pool=None) -> None:
    await check_offer(message, state, pool, (message.text or message.caption or "").strip(), seller_of(message),
                      album=bool(message.media_group_id))


@router.message(CheckFSM.collect, F.chat.type == "private", ~F.text.startswith("/"), fresh_step.stale)
async def on_stale_collect(message: Message, state: FSMContext) -> None:
    """Сбор объявлений брошен давно: сообщение — уже не объявление для сравнения."""
    from bot.handlers import inbox_choice
    await inbox_choice.after_stale_step(message, state)


async def check_offer(message: Message, state: FSMContext, pool, text: str, seller: dict, *,
                      album: bool = False) -> None:
    """Проверить одно объявление. message — куда отвечать; его from_user — кто проверяет."""
    if not text and not seller:
        await message.answer("Нужен текст объявления, пересланный пост или @имя продавца. С картинки пока не читаю.",
                             reply_markup=cancel_kb())
        return
    if album and not text:
        return        # остальные фото альбома: подпись приходит с первым
    why = _wait(message.from_user.id)
    if why:
        await message.answer(why, reply_markup=cancel_kb())
        return
    wait = await message.answer("Проверяю…")
    try:
        offer = await pc.check(pool, text, seller)
    except Exception:
        log.exception("pay_check: проверка не удалась")
        await wait.edit_text("⚠️ Проверка не удалась. Попробуйте ещё раз через минуту.", reply_markup=cancel_kb())
        return
    await state.set_state(CheckFSM.collect)
    await fresh_step.mark(state)
    offers = [*((await state.get_data()).get("offers") or []), offer][-pc.MAX_OFFERS:]
    await state.update_data(offers=offers)
    answer, rows = pc.report(offer, len(offers))
    await wait.edit_text(answer, parse_mode="HTML", reply_markup=_kb(rows), link_preview_options=NO_PREVIEW)
