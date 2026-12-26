"""«Забытые деньги» (services/sales_forgotten): найти и ответить по одному нажатию."""
from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Message

from services import sales_forgotten as sf

router = Router(name="sales_forgotten")

EXPORT_HELP = (
    "📥 <b>Без подключения аккаунта</b>\n\n1. Откройте Telegram Desktop на компьютере.\n"
    "2. Настройки → Продвинутые → Экспорт данных из Telegram.\n"
    "3. Отметьте только «Личные чаты», снимите фото и видео, формат выберите JSON.\n"
    "4. Пришлите сюда файл result.json.\n\nСообщения сохранятся зашифрованными, клиентам ничего не уйдёт.")


def _kb(rows: list) -> InlineKeyboardMarkup:
    def one(b: dict) -> InlineKeyboardButton:
        if b.get("copy"):
            return InlineKeyboardButton(text=b["text"], copy_text=CopyTextButton(text=b["copy"]))
        return InlineKeyboardButton(text=b["text"][:64], url=b.get("url"), callback_data=b.get("callback"))
    return InlineKeyboardMarkup(inline_keyboard=[[one(b) for b in row] for row in rows])


async def _sources(pool, uid: int, *, found: bool) -> InlineKeyboardMarkup:
    rows = [[{"text": f"🔎 Проверить {a['label']}", "callback": f"{sf.CALLBACK_PREFIX}a:{a['id']}"}]
            for a in await sf.accounts(pool, uid)]
    if not rows:
        from bot.callbacks import AccCb
        rows = [[{"text": "📱 Подключить аккаунт", "callback": AccCb(action="add").pack()}]]
    rows.append([{"text": "📥 Прислать выгрузку переписки", "callback": f"{sf.CALLBACK_PREFIX}h"}])
    if found:
        rows.insert(0, [{"text": "▶️ Показать первого", "callback": f"{sf.CALLBACK_PREFIX}n:0"}])
    return _kb(rows)


async def _open(message: Message, uid: int, pool) -> None:
    await sf.scan_vault(pool, uid)
    found = await sf.show(pool, uid) is not None
    text = await sf.summary(pool, uid) if found else (
        "💸 <b>Забытые деньги</b>\n\nНайду в вашей переписке тех, кто спрашивал цену или хотел купить и не получил "
        "ответа, и подготовлю каждому сообщение. Отправляете вы, по одному нажатию.\n\nОткуда взять переписку?")
    await message.answer(text, parse_mode="HTML", reply_markup=await _sources(pool, uid, found=found))


@router.message(Command("forgotten"), F.chat.type == "private")
async def cmd_forgotten(message: Message, pool=None) -> None:
    await _open(message, message.from_user.id, pool)


@router.callback_query(F.data.startswith(sf.CALLBACK_PREFIX))
async def on_button(callback: CallbackQuery, pool=None) -> None:
    action, _, raw = (callback.data or "")[len(sf.CALLBACK_PREFIX):].partition(":")
    uid, msg = callback.from_user.id, callback.message
    ref = int(raw) if raw.isdecimal() and raw.isascii() and len(raw) < 19 else 0
    if msg is None or pool is None or msg.chat.type != "private":
        await callback.answer()
        return
    if action == "o":
        await callback.answer()
        await _open(msg, uid, pool)
        return
    if action == "h":
        await callback.answer()
        await msg.answer(EXPORT_HELP, parse_mode="HTML")
        return
    if action == "a":
        await callback.answer()
        wait = await msg.answer("Читаю личные чаты, это займёт до минуты…")
        _n, why = await sf.scan_account(pool, uid, ref)
        found = await sf.show(pool, uid) is not None
        await wait.edit_text(f"⚠️ {html.escape(why)}" if why else await sf.summary(pool, uid), parse_mode="HTML",
                             reply_markup=await _sources(pool, uid, found=found))
        return
    if action == "s":
        await callback.answer("Отправляю…")
        why = await sf.send(pool, uid, ref)
        await msg.answer(f"⚠️ {html.escape(why)}" if why else "✅ Отправлено")
        if why:
            return
    elif action in ("d", "x"):
        await sf.mark(pool, uid, ref, "skipped")
        await callback.answer("Убрал")
    else:
        await callback.answer()
    nxt = await sf.show(pool, uid, ref)
    if nxt is None:
        await msg.edit_text("✅ Готово: больше никто не ждёт ответа.")
        return
    try:
        await msg.edit_text(nxt[0], parse_mode="HTML", reply_markup=_kb(nxt[1]))
    except Exception as exc:
        # Единственная карточка: «Следующий» ведёт на неё же.
        if "not modified" not in str(exc).lower():
            raise
