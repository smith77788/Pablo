"""Telegram Behavior Radar — дверь бота для платформенных админов.

Черновик сводки приходит админу сообщением с кнопками «Опубликовать /
Перегенерировать / Отклонить». Решение идёт в services/telegram_radar, где
каждый переход — условный UPDATE: две нажатые разными админами кнопки не
опубликуют пост дважды. Команда /radar показывает настройки и последние
сводки и даёт собрать черновик сейчас (он всегда идёт на одобрение).

Кнопки видит только тот, кому пришёл черновик, но проверяем право ещё раз:
callback может прислать кто угодно, кто знает формат.
"""
from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.callbacks import RadarCb
from bot.utils.owner_error import owner_error
from services import telegram_radar as tr

log = logging.getLogger(__name__)
router = Router()

_DENIED = "Сводки Telegram Radar доступны только админам платформы."


async def _edit(callback: CallbackQuery, text: str, markup=None) -> None:
    try:
        await callback.message.edit_text(text[:4096], parse_mode="HTML", reply_markup=markup)
    except Exception:
        try:
            await callback.message.answer(text[:4096], parse_mode="HTML", reply_markup=markup)
        except Exception:
            log.debug("telegram_radar: ответ не показан", exc_info=True)


def _retry_markup(action: str, post_id: int = 0, label: str = "🔁 Попробовать снова"):
    """Выход с экрана ошибки.

    Сообщение об ошибке без кнопок — тупик: админ нажал кнопку, получил отказ
    и дальше ищет команду руками. Возвращаем тот же шаг одной кнопкой.
    """
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    kb = InlineKeyboardBuilder()
    kb.button(text=label, callback_data=RadarCb(action=action, id=int(post_id)))
    if post_id:
        kb.button(text="✖️ Отклонить", callback_data=RadarCb(action="rej", id=int(post_id)))
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(RadarCb.filter(F.action == "pub"))
async def radar_publish(callback: CallbackQuery, callback_data: RadarCb, pool, bot) -> None:
    if not await tr.is_radar_admin(pool, callback.from_user.id):
        await callback.answer(_DENIED, show_alert=True)
        return
    await callback.answer("Публикую…")
    st = await tr.load_settings(pool)
    try:
        row = await tr.publish(pool, bot, callback_data.id, st, actor_id=callback.from_user.id)
    except tr.RadarError as e:
        await callback.message.answer(f"⚠️ {owner_error(e)}", parse_mode="HTML",
                                      reply_markup=_retry_markup("pub", callback_data.id))
        return
    if row["status"] == "published":
        note = "✅ Опубликовано в канале сообщества."
    elif row["status"] == "publish_unknown":
        note = ("⚠️ Telegram не ответил: пост мог выйти. Проверьте канал, повторно сам "
                "не публикую.")
    else:
        note = f"⚠️ Не опубликовано: {html.escape(row['error'] or 'Telegram не принял пост')}."
    markup = tr.approval_markup(row["id"]) if row["status"] == "publish_failed" else None
    await _edit(callback, tr.approval_text(row) + "\n\n" + note, markup)
    if row["status"] != "publish_failed":
        await tr.close_approvals(bot, row, note, except_message=callback.message.message_id)


@router.callback_query(RadarCb.filter(F.action == "regen"))
async def radar_regenerate(callback: CallbackQuery, callback_data: RadarCb, pool) -> None:
    if not await tr.is_radar_admin(pool, callback.from_user.id):
        await callback.answer(_DENIED, show_alert=True)
        return
    await callback.answer("Пишу заново…")
    st = await tr.load_settings(pool)
    try:
        row = await tr.regenerate(pool, callback_data.id, callback.from_user.id,
                                  use_llm=st.use_llm)
    except tr.RadarError as e:
        await callback.message.answer(f"⚠️ {owner_error(e)}", parse_mode="HTML",
                                      reply_markup=_retry_markup("regen", callback_data.id))
        return
    await _edit(callback, tr.approval_text(row), tr.approval_markup(row["id"]))


@router.callback_query(RadarCb.filter(F.action == "rej"))
async def radar_reject(callback: CallbackQuery, callback_data: RadarCb, pool, bot) -> None:
    if not await tr.is_radar_admin(pool, callback.from_user.id):
        await callback.answer(_DENIED, show_alert=True)
        return
    try:
        row = await tr.reject(pool, bot, callback_data.id, callback.from_user.id)
    except tr.RadarError as e:
        await callback.answer(owner_error(e, html_escape=False), show_alert=True)
        return
    await callback.answer("Отклонено")
    await _edit(callback, tr.approval_text(row) + "\n\n✖️ Отклонено, в канал не ушло.")


@router.callback_query(RadarCb.filter(F.action == "draft"))
async def radar_draft_now(callback: CallbackQuery, pool, bot) -> None:
    if not await tr.is_radar_admin(pool, callback.from_user.id):
        await callback.answer(_DENIED, show_alert=True)
        return
    await callback.answer("Собираю черновик…")
    try:
        row = await tr.manual_draft(pool, bot, callback.from_user.id)
    except Exception:
        log.exception("telegram_radar: черновик по кнопке не собран")
        await callback.message.answer("⚠️ Черновик не собрался, подробности в журнале.",
                                      reply_markup=_retry_markup("draft", label="🔁 Собрать заново"))
        return
    if row["status"] == "skipped":
        await callback.message.answer(
            "Черновик не собран: " + html.escape(row["review_notes"] or "мало данных") + ".",
            parse_mode="HTML",
            reply_markup=_retry_markup("draft", label="🔁 Собрать заново"))
    elif row["status"] != "pending_approval":
        await callback.message.answer(
            f"Сводка за это окно уже есть: {tr.STATUS_LABELS.get(row['status'], row['status'])}.",
            reply_markup=_retry_markup("draft", label="🔁 Собрать заново"))


@router.message(Command("radar"), F.chat.type == "private")
async def radar_status(message: Message, pool) -> None:
    if not await tr.is_radar_admin(pool, message.from_user.id):
        await message.answer(_DENIED)
        return
    st = await tr.load_settings(pool)
    mode = "на одобрение админу" if st.mode == "approval_required" else "автопубликация по расписанию"
    lines = ["📡 <b>Telegram Radar</b>",
             f"Включён: {'да' if st.enabled else 'нет'} · режим: {mode}",
             f"Окно: {'неделя' if st.kind == '7d' else 'сутки'}, сравнение с нормой за 30 дней",
             f"Канал сообщества: {html.escape(st.chat) if st.chat else 'не задан'}",
             f"Время сводки: {st.hour_msk}:00 МСК", ""]
    rows = await tr.recent_posts(pool)
    if rows:
        lines.append("Последние сводки:")
        for r in rows:
            lines.append(f"• {html.escape(tr._period_label(r))} — "
                         f"{tr.STATUS_LABELS.get(r['status'], r['status'])}")
    else:
        lines.append("Сводок ещё не было.")
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    kb = InlineKeyboardBuilder()
    kb.button(text="📝 Собрать черновик сейчас", callback_data=RadarCb(action="draft"))
    await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=kb.as_markup())
