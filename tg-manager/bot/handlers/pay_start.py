"""/start pay_<тариф>_<N>m — ссылка оплаты подписки из мини-аппа, поста или менеджера продаж.

Вынесено из bot/handlers/start.py: экран один и тот же, откуда бы человек ни
пришёл; метку источника (-ig…) start.py отрезает раньше
(services/platform_acquisition).
"""
from __future__ import annotations

from aiogram.types import Message

from bot.callbacks import SubCb


async def open_pay_start(message: Message, plan_key: str) -> None:
    """plan_key — часть после «pay_», например «pro_3m» или старое «paid_3m»."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.handlers.subscription import valid_period
    # Срок из мини-аппа ведёт сразу к выбору способа оплаты этого срока.
    from services import tiers as _tiers
    months = None
    if plan_key.endswith("m"):
        months = valid_period(plan_key.rsplit("_", 1)[-1][:-1])
    # pay_<тариф>_<N>m — тариф выбран в мини-аппе (pay_paid_3m — старый
    # формат без тарифа: бот сначала спросит тариф).
    tier = _tiers.coerce_tier(plan_key.split("_", 1)[0])
    kb_pay = InlineKeyboardBuilder()
    if months:
        kb_pay.button(
            text="💳 Выбрать способ оплаты" if tier else "💳 Выбрать тариф",
            callback_data=SubCb(action="choose_period", plan="paid", months=months,
                                tier=tier),
        )
        what = (f"«{_tiers.name(tier)}» на {months} мес." if tier
                else f"Подписка на {months} мес.")
    else:
        kb_pay.button(text="💳 Перейти к оплате", callback_data=SubCb(action="menu"))
        what = "Подписка"
    kb_pay.button(text="🏠 Главное меню", callback_data="bm:main")
    kb_pay.adjust(1)
    await message.answer(
        f"💳 <b>Оформление подписки</b>\n\n"
        f"Тариф: <b>{what}</b>\n\n"
        f"Нажмите кнопку ниже, чтобы выбрать способ оплаты:",
        parse_mode="HTML",
        reply_markup=kb_pay.as_markup(),
    )
