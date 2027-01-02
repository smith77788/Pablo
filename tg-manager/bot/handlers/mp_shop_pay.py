"""Магазин «Услуги и поставщики» в главном боте: оплата звёздами и ссылки.

Счёт на корзину выставляет мини-апп (services/mini_app_mp_shop.py,
`create_invoice_link`), а списание приходит сюда: `pre_checkout` сверяет
заказы, сумму и срок счёта, `successful_payment` засчитывает оплату и выдаёт
то, что выдаётся автоматически, в одной транзакции (services/mp_shop.py).

Payload — `mpc:MP-XXXXXXXX` (одна оплата на всю корзину); с подпиской
(`uid:plan:months:PAY-…`) он не пересекается.

Ссылка на товар для чужих людей — `t.me/<бот>?start=mp-<id>`: бот отвечает
карточкой товара с кнопкой, которая открывает его в мини-аппе.
"""
from __future__ import annotations

from services.app_links import app_route

import html
import logging

import asyncpg
from aiogram import F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import Message, PreCheckoutQuery

from bot.utils.op_helpers import terminal_kb
from services import mp_shop

log = logging.getLogger(__name__)
router = Router(name="mp_shop_pay")

_PAYLOAD = r"^mpc:MP-[A-Z0-9]{8}$"


def open_kb(ref: str, text: str = "🛒 Открыть в магазине"):
    """Кнопка, которая открывает в мини-аппе товар (`s<id>`), заказ (`o<id>`)
    или поставщика (`p<id>`). Без адреса мини-аппа — выход в меню."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    try:
        from bot.handlers.botmother_menu import _valid_mini_app_url
        from config import MINI_APP_URL
        url = _valid_mini_app_url((MINI_APP_URL or "").split("#")[0])
    except Exception:
        log.debug("mp_shop: адрес мини-аппа недоступен", exc_info=True)
        url = None
    if not url:
        return terminal_kb()
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text=text, web_app=WebAppInfo(url=app_route(url, f"obj:mp.{ref}")))]])


@router.pre_checkout_query(F.invoice_payload.regexp(_PAYLOAD))
async def on_mp_pre_checkout(query: PreCheckoutQuery, pool: asyncpg.Pool) -> None:
    """Последняя проверка корзины перед списанием (Telegram ждёт ответ 10 с)."""
    try:
        orders = await mp_shop.orders_for_payload(pool, query.invoice_payload)
        reason = mp_shop.precheck_verdict(orders, query.from_user.id,
                                          query.total_amount, query.currency)
        if reason is None and not mp_shop.sales_enabled():
            reason = "Продажи в магазине сейчас выключены. Деньги не списаны."
    except Exception:
        log.exception("mp_shop pre_checkout: проверка заказа упала")
        reason = "Не удалось проверить заказ. Попробуйте через минуту."
    if reason:
        await query.answer(ok=False, error_message=reason)
    else:
        await query.answer(ok=True)


@router.message(F.successful_payment.invoice_payload.regexp(_PAYLOAD))
async def on_mp_paid(message: Message, pool: asyncpg.Pool) -> None:
    sp = message.successful_payment
    try:
        orders = await mp_shop.confirm_stars_payment(
            pool, sp.invoice_payload, message.from_user.id,
            sp.telegram_payment_charge_id, sp.total_amount)
    except Exception:
        log.exception("mp_shop: оплата не записана user=%s charge=%s",
                      message.from_user.id, sp.telegram_payment_charge_id)
        await message.answer(
            "⚠️ Оплата получена, но заказ не удалось отметить автоматически. "
            "Напишите в поддержку и укажите ID платежа "
            f"<code>{html.escape(sp.telegram_payment_charge_id)}</code>.",
            parse_mode="HTML", reply_markup=terminal_kb())
        return
    for order in orders:   # пусто — повторная доставка того же платежа
        await after_paid(pool, order, message.bot)


async def after_paid(pool, order: dict, bot) -> None:
    """Сообщить покупателю и поставщику, что заказ оплачен (и выдан)."""
    oid = int(order["id"])
    full = await mp_shop.get_order(pool, oid, int(order["buyer_id"]))
    delivered = bool(full and full["status"] == "delivered")
    if delivered:
        text = mp_shop.delivery_text(full, full["items"])
    else:
        text = (f"✅ <b>Заказ №{oid} оплачен.</b>\nПоставщик выдаст его вручную; "
                "ход заказа и переписка — в магазине, во вкладке «Заказы».")
    kb = open_kb(f"o{oid}", "🧾 Открыть заказ")
    await mp_shop.notify(pool, order["buyer_id"], text, bot, reply_markup=kb)
    owner = await pool.fetchval("SELECT owner_id FROM mp_providers WHERE id=$1",
                                order["provider_id"])
    if owner:
        await mp_shop.notify(
            pool, owner,
            f"🛒 <b>Новый заказ №{oid}</b>: {html.escape(order.get('title') or '')} × "
            f"{order['qty']}.\n" + ("Выдан автоматически со склада." if delivered else
                                   "Выдайте его в мини-аппе, в заказе."),
            bot, reply_markup=kb, pref="mp_shop")


@router.message(CommandStart(deep_link=True, magic=F.args.regexp(r"^mp-\d{1,12}$")))
async def on_mp_link(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    """Ссылка на товар, которой поделились: карточка и кнопка «Открыть»."""
    sid = int(command.args.split("-", 1)[1])
    page = await mp_shop.service_page(pool, sid)
    svc = (page or {}).get("service") or {}
    if not svc or not svc.get("is_active") or svc.get("provider_status") != "verified":
        await message.answer("Эта услуга больше не продаётся.", reply_markup=terminal_kb())
        return
    from services.provider_marketplace import format_cents
    rate = (f"⭐ {float(svc['rating']):.1f} · " if float(svc.get("rating") or 0) > 0 else "")
    await message.answer(
        f"{html.escape(svc.get('cover') or '🛒')} <b>{html.escape(svc['title'])}</b>\n"
        f"{html.escape(format_cents(svc['price_cents'], svc['currency']))} · "
        f"{rate}{html.escape(svc.get('provider_name') or '')}\n\n"
        f"{html.escape((svc.get('description') or '')[:600])}",
        parse_mode="HTML", reply_markup=open_kb(f"s{sid}"))
