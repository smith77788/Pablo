"""Утренний план CRM: кнопка «Не присылать план» в самом сообщении.

Отключить можно там же, где план мешает (services/crm_morning_plan). Вернуть —
кнопкой в ответе. Отдельный модуль: bot/handlers/crm.py заморожен по размеру.
"""
import logging

import asyncpg
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.callbacks import SalesOrderCb
from bot.utils.op_helpers import safe_answer

router = Router()
log = logging.getLogger(__name__)


@router.callback_query(F.data.in_({"crmplan:off", "crmplan:on"}))
async def crm_morning_plan_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    from services.crm_morning_plan import set_enabled

    on = callback.data == "crmplan:on"
    try:
        await set_enabled(pool, callback.from_user.id, on)
    except Exception:
        log.exception("crm_morning_plan_toggle uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback, "План снова будет приходить" if on else "План больше не придёт")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Не присылать план" if on else "Присылать план снова",
        callback_data="crmplan:off" if on else "crmplan:on")]])
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass


@router.callback_query(F.data.in_({"crmplan:nudgeoff", "crmplan:nudgeon"}) |
                       F.data.startswith("crmplan:nudgeoff:"))
async def crm_reply_nudge_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Не напоминать» под напоминанием о ждущих клиентах (services/crm_reply_timer)."""
    from services.crm_reply_timer import set_enabled

    on = callback.data == "crmplan:nudgeon"
    try:
        await set_enabled(pool, callback.from_user.id, on)
    except Exception:
        log.exception("crm_reply_nudge_toggle uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback, "Снова буду напоминать" if on else "Больше не напомню. Включить — в настройках CRM")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Не напоминать" if on else "Напоминать снова",
        callback_data="crmplan:nudgeoff" if on else "crmplan:nudgeon")]])
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass


@router.callback_query(F.data.in_({"fleetday:off", "fleetday:on"}))
async def fleet_daily_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Не присылать сводку» под дневной сводкой флота (services/fleet_daily)."""
    from services.fleet_daily import set_enabled

    on = callback.data == "fleetday:on"
    try:
        await set_enabled(pool, callback.from_user.id, on)
    except Exception:
        log.exception("fleet_daily_toggle uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback,
                      "Сводка по флоту снова будет приходить" if on
                      else "Сводка по флоту больше не придёт")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Не присылать сводку" if on else "Присылать сводку снова",
        callback_data="fleetday:off" if on else "fleetday:on")]])
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        # Кнопку не перерисовали — настройка уже сохранена, и это главное.
        pass


@router.callback_query(F.data.in_({"crmplan:weekoff", "crmplan:weekon"}))
async def crm_weekly_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Не присылать сводку» под недельной сводкой CRM (services/crm_weekly)."""
    from services.crm_weekly import set_enabled

    on = callback.data == "crmplan:weekon"
    try:
        await set_enabled(pool, callback.from_user.id, on)
    except Exception:
        log.exception("crm_weekly_toggle uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback, "Сводка снова будет приходить" if on else "Сводка больше не придёт")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Не присылать сводку" if on else "Присылать сводку снова",
        callback_data="crmplan:weekoff" if on else "crmplan:weekon")]])
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass


@router.callback_query(F.data.in_({"crmplan:sadoff", "crmplan:sadon"}))
async def crm_unhappy_alert_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Не присылать такие» под сообщением о недовольном клиенте (services/crm_aftercare)."""
    from services.crm_aftercare import set_alert

    on = callback.data == "crmplan:sadon"
    try:
        await set_alert(pool, callback.from_user.id, on)
    except Exception:
        log.exception("crm_unhappy_alert_toggle uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback, "Снова буду сообщать" if on
                      else "Больше не пришлю. Недовольные останутся в утреннем плане")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Не присылать такие" if on else "Сообщать снова",
        callback_data="crmplan:sadoff" if on else "crmplan:sadon")]])
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass


@router.callback_query(F.data.startswith("crmbook:get:"))
async def crm_sales_book_file(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Скачать книгу продаж» под итогом месяца (services/crm_sales_book).

    Файл собирается по заказам того, кто нажал, — чужих данных тут не бывает.
    """
    from datetime import date

    from aiogram.types import BufferedInputFile

    from services import crm_sales_book as book

    try:
        month = date.fromisoformat(callback.data.split(":", 2)[2] + "-01")
    except ValueError:
        await safe_answer(callback, "⚠️ Не понял месяц", show_alert=True)
        return
    try:
        rows = await book.orders(pool, callback.from_user.id, month)
    except Exception:
        log.exception("crm_sales_book_file uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось собрать файл, попробуйте ещё раз", show_alert=True)
        return
    if not rows:
        await safe_answer(callback, "За этот месяц заказов нет", show_alert=True)
        return
    await safe_answer(callback)
    await callback.message.answer_document(
        BufferedInputFile(book.to_csv(rows), filename=f"sales-{month:%Y-%m}.csv"),
        caption=f"Книга продаж за {book.month_label(month)}: {len(rows)} заказов. "
                "Черновик для бухгалтера — проверьте перед подачей.")


@router.callback_query(F.data.in_({"crmbook:off", "crmbook:on"}))
async def crm_sales_book_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Не присылать» под книгой продаж."""
    from services.crm_sales_book import set_enabled

    on = callback.data == "crmbook:on"
    try:
        await set_enabled(pool, callback.from_user.id, on)
    except Exception:
        log.exception("crm_sales_book_toggle uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback, "Книга продаж снова будет приходить" if on else "Больше не пришлю")
    rows = callback.message.reply_markup.inline_keyboard[:-1] if callback.message.reply_markup else []
    kb = InlineKeyboardMarkup(inline_keyboard=[*rows, [InlineKeyboardButton(
        text="Не присылать" if on else "Присылать снова",
        callback_data="crmbook:off" if on else "crmbook:on")]])
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass


@router.callback_query(F.data == "crmbook:passport")
async def crm_business_passport(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Паспорт бизнеса за год» под книгой продаж (services/crm_business_passport)."""
    from aiogram.types import BufferedInputFile

    from services import crm_business_passport as bp

    try:
        facts = await bp.build(pool, callback.from_user.id)
    except Exception:
        log.exception("crm_business_passport uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось собрать паспорт, попробуйте ещё раз", show_alert=True)
        return
    if not facts:
        await safe_answer(callback, bp.text(None), show_alert=True)
        return
    await safe_answer(callback)
    await callback.message.answer_document(
        BufferedInputFile(bp.to_csv(facts), filename="business-passport.csv"),
        caption=bp.text(facts), parse_mode="HTML")


@router.callback_query(SalesOrderCb.filter(F.action == "inv"))
async def crm_order_invoice(callback: CallbackQuery, callback_data: SalesOrderCb, pool: asyncpg.Pool) -> None:
    """«📄 Счёт» под уведомлением о заказе (services/crm_invoice).

    Файл получает только нажавший; клиенту его отправляет человек."""
    from aiogram.types import BufferedInputFile

    from services import crm_invoice

    try:
        order = await crm_invoice.for_actor(pool, callback.from_user.id, callback_data.o)
        data = crm_invoice.build_docx(order) if order else None
    except Exception:
        log.exception("crm_order_invoice uid=%s order=%s", callback.from_user.id, callback_data.o)
        await safe_answer(callback, "⚠️ Не получилось собрать счёт, попробуйте ещё раз", show_alert=True)
        return
    if not data:
        await safe_answer(callback, "Этот заказ не найден среди ваших ботов", show_alert=True)
        return
    await safe_answer(callback)
    await callback.message.answer_document(
        BufferedInputFile(data, filename=f"invoice-{callback_data.o}.docx"),
        caption=f"Счёт по заказу №{callback_data.o}. Проверьте и перешлите клиенту сами.")


@router.callback_query(F.data == "crmbook:export")
async def crm_export_all(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Все данные CRM (архив)» под книгой продаж (services/crm_export_all).

    Архив собирается только по бизнесу того, кто нажал."""
    from aiogram.types import BufferedInputFile

    from services import crm_export_all

    try:
        data = await crm_export_all.build(pool, callback.from_user.id)
    except Exception:
        log.exception("crm_export_all uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось собрать архив, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback)
    await callback.message.answer_document(
        BufferedInputFile(data, filename="crm-export.zip"),
        caption="Все ваши данные CRM: клиенты, сделки, обещания, желания, заказы, товары. "
                "Только данные вашего бизнеса.")



async def _send_offline_qr(message: Message, uid: int, pool: asyncpg.Pool) -> None:
    from aiogram.types import BufferedInputFile

    from services import crm_offline

    try:
        bots = await crm_offline.prepare(pool, uid)
    except Exception:
        log.exception("crm_offline_qr uid=%s", uid)
        await message.answer("⚠️ Не получилось подготовить QR, попробуйте ещё раз через минуту.",
                             reply_markup=_qr_retry_kb())
        return
    if not bots:
        await message.answer(crm_offline.NO_BOT, reply_markup=_qr_retry_kb())
        return
    for b in bots:
        await message.answer_photo(
            BufferedInputFile(crm_offline.qr_png(b["url"]), filename=f"qr-{b['username']}.png"),
            caption=crm_offline.caption(b["username"], b["url"]))


def _qr_retry_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Попробовать ещё раз", callback_data="crmqr:again")]])


@router.message(Command("qr"), F.chat.type == "private")
async def crm_offline_qr(message: Message, pool: asyncpg.Pool) -> None:
    """/qr — QR для кассы: покупатель в магазине пишет боту сам (services/crm_offline)."""
    await _send_offline_qr(message, message.from_user.id, pool)


@router.callback_query(F.data == "crmqr:again")
async def crm_offline_qr_again(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    await _send_offline_qr(callback.message, callback.from_user.id, pool)


def _site_base() -> str:
    """Внешний адрес сервера для страницы сайта: PUBLIC_BASE_URL или адрес мини-аппа."""
    from urllib.parse import urlsplit

    from config import MINI_APP_URL, PUBLIC_BASE_URL
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL.rstrip("/")
    u = urlsplit(MINI_APP_URL or "")
    return f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else ""


def _site_kb(published: bool, has_data: bool) -> InlineKeyboardMarkup:
    if not has_data:
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text="Проверить ещё раз", callback_data="crmsite:show")]])
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Снять с публикации" if published else "Опубликовать",
        callback_data="crmsite:off" if published else "crmsite:on")]])


async def _site_screen(pool: asyncpg.Pool, uid: int) -> tuple[str, InlineKeyboardMarkup]:
    from services import crm_site

    d = await crm_site.gather(pool, uid)
    slug, published = await crm_site.state(pool, uid)
    base = _site_base()
    url = crm_site.page_url(base, slug) if slug and base else None
    return crm_site.preview(d, url, published), _site_kb(published, bool(d))


@router.message(Command("site"), F.chat.type == "private")
async def crm_site_cmd(message: Message, pool: asyncpg.Pool) -> None:
    """/site — страница-витрина из каталога бота-продавца (services/crm_site)."""
    try:
        text, kb = await _site_screen(pool, message.from_user.id)
    except Exception:
        log.exception("crm_site_cmd uid=%s", message.from_user.id)
        await message.answer("⚠️ Не получилось собрать сайт, попробуйте ещё раз через минуту.",
                             reply_markup=_site_kb(False, False))
        return
    await message.answer(text, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)


@router.callback_query(F.data.in_({"crmsite:on", "crmsite:off", "crmsite:show"}))
async def crm_site_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """Опубликовать или снять страницу — только по нажатию владельца."""
    from services import crm_site

    uid = callback.from_user.id
    try:
        if callback.data != "crmsite:show":
            if callback.data == "crmsite:on" and not _site_base():
                await safe_answer(callback, "Адрес сервера не настроен, страницу пока не открыть", show_alert=True)
                return
            await crm_site.set_published(pool, uid, callback.data == "crmsite:on")
        text, kb = await _site_screen(pool, uid)
    except Exception:
        log.exception("crm_site_toggle uid=%s", uid)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback, {"crmsite:on": "Страница опубликована", "crmsite:off": "Страница снята"}
                      .get(callback.data, ""))
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
    except Exception:
        pass


@router.callback_query(F.data.in_({"crmplan:mentoroff", "crmplan:mentoron"}))
async def crm_mentor_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Без советов ИИ» под недельной сводкой (services/crm_mentor)."""
    from services import crm_mentor
    from services.crm_weekly import _markup

    on = callback.data == "crmplan:mentoron"
    try:
        await crm_mentor.set_enabled(pool, callback.from_user.id, on)
    except Exception:
        log.exception("crm_mentor_toggle uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback, "Советы ИИ снова будут в сводке" if on else "Советов ИИ больше не будет")
    rows = _markup(True).inline_keyboard
    if not on:
        rows = [[InlineKeyboardButton(text="Советы ИИ снова", callback_data="crmplan:mentoron")]
                if row and row[0].callback_data == "crmplan:mentoroff" else row for row in rows]
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass
