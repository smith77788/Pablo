"""/platform_sales — менеджер продаж администратора продаёт подписку Infragram.

Команда только для администратора платформы. Показывает его менеджеров продаж
и по кнопке заводит у выбранного товары «Infragram Старт/Про/Бизнес» с ценами
из services/tiers (повторное нажатие выравнивает цены, товаров не плодит).
Когда менеджер называет такой товар, под ответом клиенту появляется кнопка
оплаты этого тарифа в главном боте — services/platform_acquisition.
"""
from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import PlatformSalesCb
from bot.utils.op_helpers import terminal_kb
from bot.utils.owner_error import owner_error
from services import platform_acquisition as pacq

log = logging.getLogger(__name__)
router = Router(name="platform_sales")

_HOW = (
    "Менеджер с тарифами Infragram отвечает только тем, кто написал ему сам. "
    "Когда он называет тариф, под ответом появляется кнопка оплаты в главном боте: "
    "звёзды или USDT, как в /subscription. Чтобы менеджер не собирал адрес и "
    "телефон, выключите у него приём заказов в «Настройке менеджера»."
)


async def _screen(pool, uid: int) -> tuple[str, object]:
    from services import bot_sales_persona as bsp
    personas = await bsp.list_personas(pool, uid)
    kb = InlineKeyboardBuilder()
    if not personas:
        return ("🧭 <b>Продажа подписки Infragram</b>\n\nУ вас пока нет менеджера продаж. "
                "Создайте его в мини-аппе: «Продажи» → «Менеджер продаж», "
                "и привяжите к своему боту.\n\n" + _HOW), terminal_kb()
    from services import platform_agent as pa
    state_line = ("🟢 Агент роста включён: менеджер отвечает новичкам в этом боте, дожимает "
                  "и присылает отчёт в 9:00." if pa.enabled() else
                  "⚪️ Агент роста выключен (переменная PLATFORM_AGENT на сервере).")
    lines = ["🧭 <b>Продажа подписки Infragram</b>", "", state_line, "", _HOW, "",
             "Ваши менеджеры:"]
    for p in personas[:10]:
        state = "включён" if p.get("is_active") else "выключен"
        lines.append(f"• {html.escape(str(p.get('name') or 'Без имени'))} — {state}")
        kb.button(text=f"➕ Тарифы для «{str(p.get('name') or 'менеджера')[:24]}»",
                  callback_data=PlatformSalesCb(action="tiers", pid=int(p["id"])))
    if pa.enabled():
        kb.button(text="🎓 Проверить менеджера Infragram",
                  callback_data=PlatformSalesCb(action="exam"))
    kb.adjust(1)
    return "\n".join(lines), kb.as_markup()


@router.message(Command("platform_sales"), F.chat.type == "private")
async def cmd_platform_sales(message: Message, pool=None) -> None:
    uid = int(message.from_user.id)
    if not pacq.is_platform_owner(uid) or pool is None:
        await message.answer("Команда доступна только администратору платформы.",
                             reply_markup=terminal_kb())
        return
    try:
        text, kb = await _screen(pool, uid)
    except Exception:
        log.warning("platform_sales: экран не собрался", exc_info=True)
        await message.answer("Экран сейчас не собрался. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(PlatformSalesCb.filter(F.action == "tiers"))
async def cb_tiers(call: CallbackQuery, callback_data: PlatformSalesCb, pool=None) -> None:
    uid = int(call.from_user.id)
    if not pacq.is_platform_owner(uid) or pool is None:
        await call.answer("Только для администратора платформы.", show_alert=True)
        return
    try:
        res = await pacq.ensure_tier_products(pool, int(callback_data.pid), uid)
    except (LookupError, PermissionError, ValueError) as e:
        await call.answer(owner_error(e, html_escape=False)[:190], show_alert=True)
        return
    except Exception:
        log.warning("platform_sales: тарифы не заведены", exc_info=True)
        await call.answer("Не получилось. Попробуйте позже.", show_alert=True)
        return
    await call.answer()
    await call.message.answer(
        f"✅ Тарифы Infragram у менеджера: добавлено {res['created']}, "
        f"цены обновлены у {res['updated']}. Цены взяты из текущих тарифов подписки.",
        reply_markup=terminal_kb())


@router.callback_query(PlatformSalesCb.filter(F.action == "exam"))
async def cb_exam(call: CallbackQuery, callback_data: PlatformSalesCb, pool=None) -> None:
    """Прогнать проверочные диалоги менеджера (services/platform_sales_exam)."""
    from services import platform_sales_exam as exam
    uid = int(call.from_user.id)
    if not pacq.is_platform_owner(uid) or pool is None:
        await call.answer("Только для администратора платформы.", show_alert=True)
        return
    await call.answer("Проверяю, это займёт около минуты.")
    try:
        run = await exam.run_exam(pool, reason="manual")
    except Exception:
        log.warning("platform_sales: проверка менеджера упала", exc_info=True)
        await call.message.answer("Проверка не прошла до конца. Попробуйте позже.",
                                  reply_markup=terminal_kb())
        return
    await call.message.answer(exam.render_result(run), parse_mode="HTML",
                              reply_markup=terminal_kb())


async def answer_newcomer(message: Message, pool=None) -> bool:
    """Новичок написал в главный бот словами, и этот текст не взял ни один шаг.

    Отвечает «Менеджер Infragram» (services/platform_agent): только тем, кто
    пишет сам и ещё не платил. Под ответом — кнопка оплаты названного тарифа.
    False — агент выключен или человек не новичок: бот молчит, как раньше."""
    import aiohttp
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from services import platform_agent as pa
    from services import sales_shop as shop_svc
    from services.bot_sales_persona import to_telegram_html
    text = (message.text or "").strip()
    if pool is None or not text or text.startswith("/") or message.chat.type != "private":
        return False
    try:
        if not await pa.eligible(pool, message.from_user.id):
            return False
        shop = await pa.main_shop(pool)
        if shop is None:
            return False
        if await pa.customer_of_another_shop(pool, message.from_user.id, shop["bot_id"]):
            return False
        u = message.from_user
        user = {"id": u.id, "username": u.username, "first_name": u.first_name,
                "last_name": u.last_name}
        try:
            await message.bot.send_chat_action(message.chat.id, "typing")
        except Exception:
            log.debug("platform_sales: «печатает» не показано", exc_info=True)
        res = await shop_svc.say(pool, shop, user, text)
        if res and res.get("reply"):
            rows = [[InlineKeyboardButton(text=b["text"], url=b["url"]) for b in row]
                    for row in (pa.reply_markup(res) or {}).get("inline_keyboard", [])]
            await message.answer(to_telegram_html(res["reply"]), parse_mode="HTML",
                                 reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)
        if res:
            async with aiohttp.ClientSession() as http:
                await shop_svc.after(pool, http, shop, user, text, res)
        return bool(res)
    except Exception:
        log.warning("platform_sales: менеджер не ответил новичку", exc_info=True)
        return False
