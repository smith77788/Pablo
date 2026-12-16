"""Approval workflow для опасных массовых операций."""

from __future__ import annotations
import logging
import asyncpg
from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bot.callbacks import ApprovalCb
from bot.utils.event_status import mark_handled_error
from bot.utils.op_helpers import safe_answer, terminal_kb

from bot.utils.owner_error import owner_error  # noqa: E402

router = Router()


from bot.utils.op_names import op_name as _op_name  # noqa: E402
log = logging.getLogger(__name__)


def _approval_kb(op_id: int, confirmed: bool = False):
    kb = InlineKeyboardBuilder()
    if not confirmed:
        kb.button(
            text="✅ Подтвердить",
            callback_data=ApprovalCb(action="confirm", op_id=op_id),
        )
    kb.button(text="❌ Отмена", callback_data=ApprovalCb(action="cancel", op_id=op_id))
    kb.adjust(2)
    return kb.as_markup()


@router.callback_query(ApprovalCb.filter(F.action == "confirm"))
async def cb_approval_confirm(
    callback: CallbackQuery, callback_data: ApprovalCb, pool: asyncpg.Pool
) -> None:
    op_id = callback_data.op_id
    try:
        op = await pool.fetchrow(
            "SELECT op_type, total_items, owner_id FROM operation_queue WHERE id=$1 AND status='waiting_approval'",
            op_id,
        )
    except Exception as exc:
        mark_handled_error(f"approval_confirm fetch: {exc}")
        await callback.answer("⚠️ Не удалось подтвердить операцию. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    if not op or op["owner_id"] != callback.from_user.id:
        await callback.answer("Операция не найдена или нет прав.", show_alert=True)
        return
    await safe_answer(callback)
    try:
        await pool.execute(
            "UPDATE operation_queue SET requires_approval=FALSE, approved_at=now(), approved_by=$1, status='pending' WHERE id=$2 AND status='waiting_approval'",
            callback.from_user.id,
            op_id,
        )
    except Exception as exc:
        from html import escape
        mark_handled_error(f"approval_confirm update: {exc}")
        await callback.message.edit_text(
            f"❌ <b>Ошибка подтверждения операции:</b>\n<code>{owner_error(exc)}</code>",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return
    from bot.callbacks import BmCb

    _kb = InlineKeyboardBuilder()
    _kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    _kb.adjust(1)
    if op:
        await callback.message.edit_text(
            f"✅ <b>Операция #{op_id} подтверждена</b>\n\n"
            f"Тип: <b>{_op_name(op['op_type'])}</b>\n"
            f"Целей: {op['total_items'] or '?'}\n\n"
            "Поставлена в очередь на выполнение.",
            parse_mode="HTML",
            reply_markup=_kb.as_markup(),
        )
    else:
        await callback.message.edit_text(
            "✅ Операция подтверждена и поставлена в очередь.",
            reply_markup=_kb.as_markup(),
        )


@router.callback_query(ApprovalCb.filter(F.action == "cancel"))
async def cb_approval_cancel(
    callback: CallbackQuery, callback_data: ApprovalCb, pool: asyncpg.Pool
) -> None:
    op_id = callback_data.op_id
    try:
        op_check = await pool.fetchval(
            "SELECT owner_id FROM operation_queue WHERE id=$1 AND status='waiting_approval'",
            op_id,
        )
    except Exception as exc:
        mark_handled_error(f"approval_cancel fetch: {exc}")
        await callback.answer("⚠️ Не удалось отменить операцию. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    if not op_check or op_check != callback.from_user.id:
        await callback.answer("Операция не найдена или нет прав.", show_alert=True)
        return
    try:
        from services import operation_bus as _obus

        cancelled = await _obus.cancel(
            pool, op_id, callback.from_user.id,
            allow=("waiting_approval",))
    except Exception:
        await callback.answer("⚠️ Не удалось отменить операцию. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    if not cancelled:
        await callback.answer("Действие по этой карточке уже недоступно. Обновите её.", show_alert=True)
        return
    await safe_answer(callback)
    from bot.callbacks import BmCb

    _kb = InlineKeyboardBuilder()
    _kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    _kb.adjust(1)
    await callback.message.edit_text(
        f"❌ <b>Операция #{op_id} отменена.</b>",
        parse_mode="HTML",
        reply_markup=_kb.as_markup(),
    )
