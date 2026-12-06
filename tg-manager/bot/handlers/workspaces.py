"""Multi-user Workspace management — Enterprise tier."""

from __future__ import annotations
import logging
import asyncpg
from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
import html as _html
from bot.callbacks import WorkspaceCb, BmCb
from bot.utils.picker_cap import cap_slice as _cap, cap_note_button as _cap_note

def _esc(s: str) -> str:
    return _html.escape(str(s) if s else "")
from bot.states import WorkspaceFSM
from bot.keyboards import subscription_locked_markup
from bot.utils.subscription import require_plan, locked_text
from database import db
from bot.utils.op_helpers import safe_answer, terminal_kb
from bot.utils.fmt import plural

router = Router()
log = logging.getLogger(__name__)


def _ws_main_kb() -> ...:
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Создать пространство", callback_data=WorkspaceCb(action="create"))
    kb.button(text="🔗 Войти по коду", callback_data=WorkspaceCb(action="join"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="settings"))
    kb.adjust(1)
    return kb.as_markup()


def _ws_view_kb(ws_id: int, is_owner: bool) -> ...:
    kb = InlineKeyboardBuilder()
    if is_owner:
        kb.button(
            text="👥 Участники",
            callback_data=WorkspaceCb(action="members", ws_id=ws_id),
        )
        kb.button(
            text="🔗 Пригласить",
            callback_data=WorkspaceCb(action="invite", ws_id=ws_id),
        )
        kb.button(
            text="🗑 Удалить", callback_data=WorkspaceCb(action="leave", ws_id=ws_id)
        )
    else:
        kb.button(
            text="👥 Участники",
            callback_data=WorkspaceCb(action="members", ws_id=ws_id),
        )
        kb.button(
            text="🚪 Покинуть", callback_data=WorkspaceCb(action="leave", ws_id=ws_id)
        )
    kb.button(text="◀️ Назад", callback_data=WorkspaceCb(action="menu"))
    kb.adjust(2, 1)
    return kb.as_markup()


@router.callback_query(WorkspaceCb.filter(F.action == "menu"))
async def cb_ws_menu(callback: CallbackQuery, pool: asyncpg.Pool, state: FSMContext) -> None:
    await state.clear()
    if not await require_plan(pool, callback.from_user.id, "enterprise"):

        await safe_answer(callback)
        await callback.message.edit_text(
            locked_text("Workspaces", "enterprise"),
            reply_markup=subscription_locked_markup("enterprise", back_callback=BmCb(action="settings")),
        )
        return
    await safe_answer(callback)
    workspaces = await db.get_user_workspaces(pool, callback.from_user.id)
    kb = InlineKeyboardBuilder()
    _shown = _cap(workspaces)
    for ws in _shown:
        role_icon = "👑" if ws["role"] == "owner" else "👤"
        kb.button(
            text=f"{role_icon} {ws['name']} ({ws['member_count']} участ.)",
            callback_data=WorkspaceCb(action="view", ws_id=ws["id"]),
        )
    _cap_note(kb, workspaces, _shown, what="grp")
    kb.button(text="➕ Создать пространство", callback_data=WorkspaceCb(action="create"))
    kb.button(text="🔗 Войти по коду", callback_data=WorkspaceCb(action="join"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="settings"))
    kb.adjust(1)
    text = (
        "🏢 <b>Пространства</b>\n\n"
        "Пространства позволяют командам совместно управлять инфраструктурой.\n\n"
    )
    if workspaces:
        text += f"Вы участник <b>{len(workspaces)}</b> пространств:"
    else:
        text += "У вас пока нет пространств."
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=kb.as_markup()
    )


@router.callback_query(WorkspaceCb.filter(F.action == "view"))
async def cb_ws_view(
    callback: CallbackQuery, callback_data: WorkspaceCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    # Номер workspace приходит из данных кнопки, то есть от клиента. Берём
    # workspace только вместе с проверкой членства — иначе посторонний читал бы
    # чужое название, описание и весь список участников по одному номеру.
    ws = await db.get_workspace(pool, callback_data.ws_id, viewer_id=callback.from_user.id)
    if not ws:
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=WorkspaceCb(action="menu"))
        await callback.message.edit_text(
            "❌ Пространство не найдено.", reply_markup=kb.as_markup()
        )
        return
    is_owner = ws["owner_id"] == callback.from_user.id
    members = await db.get_workspace_members(
        pool, callback_data.ws_id, viewer_id=callback.from_user.id
    )
    role_map = {m["user_id"]: m["role"] for m in members}
    user_role = role_map.get(callback.from_user.id, "?")
    text = (
        f"🏢 <b>{_esc(ws['name'])}</b>\n"
        f"Ваша роль: <code>{user_role}</code>\n"
        f"Участников: {len(members)}\n"
    )
    if ws.get("description"):
        text += f"\n{_esc(ws['description'])}"
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=_ws_view_kb(callback_data.ws_id, is_owner)
    )


@router.callback_query(WorkspaceCb.filter(F.action == "members"))
async def cb_ws_members(
    callback: CallbackQuery, callback_data: WorkspaceCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    members = await db.get_workspace_members(
        pool, callback_data.ws_id, viewer_id=callback.from_user.id
    )
    if not members:
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=WorkspaceCb(action="menu"))
        await callback.message.edit_text(
            "❌ Пространство не найдено.", reply_markup=kb.as_markup()
        )
        return
    lines = []
    for m in members:
        name = m.get("first_name") or m.get("username") or str(m["user_id"])
        role_icon = {"owner": "👑", "admin": "⚙️", "member": "👤", "viewer": "👁"}.get(
            m["role"], "❓"
        )
        lines.append(f"{role_icon} {name} — <code>{m['role']}</code>")
    text = "👥 <b>Участники пространства</b>\n\n" + (
        "\n".join(lines) if lines else "Нет участников."
    )
    kb = InlineKeyboardBuilder()
    kb.button(
        text="◀️ Назад",
        callback_data=WorkspaceCb(action="view", ws_id=callback_data.ws_id),
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=kb.as_markup()
    )


@router.callback_query(WorkspaceCb.filter(F.action == "invite"))
async def cb_ws_invite(
    callback: CallbackQuery, callback_data: WorkspaceCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    code = await db.create_workspace_invite(
        pool, callback_data.ws_id, callback.from_user.id
    )
    if code is None:
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=WorkspaceCb(action="menu"))
        await callback.message.edit_text(
            "❌ Приглашать в пространство может только его владелец или админ.",
            reply_markup=kb.as_markup(),
        )
        return
    kb = InlineKeyboardBuilder()
    kb.button(
        text="◀️ Назад",
        callback_data=WorkspaceCb(action="view", ws_id=callback_data.ws_id),
    )
    await callback.message.edit_text(
        f"🔗 <b>Ссылка-приглашение создана</b>\n\n"
        f"Код: <code>{code}</code>\n\n"
        f"До 5 пользователей могут войти по этому коду через меню «Пространства» → «Войти по коду».\n"
        f"Код действует {db.WORKSPACE_INVITE_TTL_DAYS} дней, потом перестаёт работать.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(WorkspaceCb.filter(F.action == "create"))
async def cb_ws_create(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.set_state(WorkspaceFSM.entering_name)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=WorkspaceCb(action="menu"))
    await callback.message.edit_text(
        "➕ <b>Создать пространство</b>\n\nВведите название пространства (до 64 символов):",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(WorkspaceFSM.entering_name)
async def msg_ws_name(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    name = (message.text or "").strip()
    if not name or len(name) > 64:
        await message.answer(
            "❌ Название должно быть от 1 до 64 символов. Попробуйте снова:",
            reply_markup=terminal_kb(),
        )
        return
    await state.update_data(ws_name=name)
    await state.set_state(WorkspaceFSM.entering_description)
    kb = InlineKeyboardBuilder()
    kb.button(text="⏭ Пропустить", callback_data=WorkspaceCb(action="skip_desc"))
    kb.button(text="❌ Отмена", callback_data=WorkspaceCb(action="menu"))
    kb.adjust(1)
    await message.answer(
        f"✅ Название: <b>{_esc(name)}</b>\n\nВведите описание (необязательно) или нажмите Пропустить:",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(WorkspaceFSM.entering_description)
async def msg_ws_desc(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    if not await require_plan(pool, message.from_user.id, "enterprise"):
        await state.clear()
        await message.answer(
            locked_text("Workspaces", "enterprise"),
            parse_mode="HTML",
            reply_markup=subscription_locked_markup("enterprise", back_callback=BmCb(action="settings")),
        )
        return
    description = (message.text or "").strip()[:256]
    data = await state.get_data()
    name = data.get("ws_name", "Workspace")
    await state.clear()
    ws_id = await db.create_workspace(pool, message.from_user.id, name, description)
    kb = InlineKeyboardBuilder()
    kb.button(
        text="🏢 Открыть пространство",
        callback_data=WorkspaceCb(action="view", ws_id=ws_id),
    )
    kb.button(text="◀️ К списку", callback_data=WorkspaceCb(action="menu"))
    kb.adjust(1)
    await message.answer(
        f"✅ <b>Пространство создано!</b>\n\n🏢 {_esc(name)}\n\nID: <code>{ws_id}</code>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(WorkspaceCb.filter(F.action == "skip_desc"))
async def cb_ws_skip_desc(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    data = await state.get_data()
    name = data.get("ws_name", "Workspace")
    await state.clear()
    ws_id = await db.create_workspace(pool, callback.from_user.id, name, "")
    kb = InlineKeyboardBuilder()
    kb.button(
        text="🏢 Открыть пространство",
        callback_data=WorkspaceCb(action="view", ws_id=ws_id),
    )
    kb.button(text="◀️ К списку", callback_data=WorkspaceCb(action="menu"))
    kb.adjust(1)
    await callback.message.edit_text(
        f"✅ <b>Пространство создано!</b>\n\n🏢 {_esc(name)}\n\nID: <code>{ws_id}</code>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(WorkspaceCb.filter(F.action == "join"))
async def cb_ws_join(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.set_state(WorkspaceFSM.entering_invite_code)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=WorkspaceCb(action="menu"))
    await callback.message.edit_text(
        "🔗 <b>Войти в пространство</b>\n\nВведите код приглашения:",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(WorkspaceFSM.entering_invite_code)
async def msg_ws_invite_code(
    message: Message, state: FSMContext, pool: asyncpg.Pool
) -> None:
    code = (message.text or "").strip()
    if not code or len(code) > 100:
        kb = InlineKeyboardBuilder()
        kb.button(text="❌ Отмена", callback_data=WorkspaceCb(action="menu"))
        await message.answer(
            "⚠️ Введите корректный код приглашения (до 100 символов).",
            reply_markup=kb.as_markup(),
        )
        return
    try:
        ws_id = await db.use_workspace_invite(pool, code, message.from_user.id)
    except Exception:
        log.exception("workspace join failed uid=%s", message.from_user.id)
        cancel = InlineKeyboardBuilder()
        cancel.button(text="❌ Отмена", callback_data=WorkspaceCb(action="menu"))
        await message.answer(
            "⚠️ Не удалось подтвердить вход. Попробуйте отправить код ещё раз.",
            reply_markup=cancel.as_markup(),
        )
        return
    await state.clear()
    if not ws_id:
        kb = InlineKeyboardBuilder()
        kb.button(text="🔄 Попробовать снова", callback_data=WorkspaceCb(action="join"))
        kb.button(text="◀️ Назад", callback_data=WorkspaceCb(action="menu"))
        kb.adjust(1)
        await message.answer(
            "❌ Неверный или истёкший код приглашения.",
            reply_markup=kb.as_markup(),
        )
        return
    kb = InlineKeyboardBuilder()
    kb.button(
        text="🏢 Открыть пространство",
        callback_data=WorkspaceCb(action="view", ws_id=ws_id),
    )
    kb.adjust(1)
    await message.answer(
        "✅ <b>Вы вошли в пространство!</b>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(WorkspaceCb.filter(F.action == "leave"))
async def cb_ws_leave(
    callback: CallbackQuery, callback_data: WorkspaceCb, pool: asyncpg.Pool
) -> None:
    """Подтверждение перед выходом или удалением.

    Раньше «🚪 Покинуть» выводило из пространства сразу, с первого нажатия, а
    владелец под кнопкой «🗑 Удалить» получал «владелец не может покинуть» —
    кнопка обещала удаление, которого в боте не было вовсе.
    """
    await safe_answer(callback)
    ws_id = callback_data.ws_id
    ws = await db.get_workspace(pool, ws_id, viewer_id=callback.from_user.id)
    if not ws:
        await callback.message.edit_text(
            "⚠️ Пространство не найдено или вы в нём уже не состоите.",
            reply_markup=terminal_kb(back=WorkspaceCb(action="menu")),
        )
        return
    name = _esc(ws.get("name"))
    kb = InlineKeyboardBuilder()
    if ws["owner_id"] == callback.from_user.id:
        members = await db.get_workspace_members(pool, ws_id, viewer_id=callback.from_user.id)
        others = max(len(members or []) - 1, 0)
        kb.button(text="🗑 Да, удалить", callback_data=WorkspaceCb(action="delete_yes", ws_id=ws_id))
        kb.button(text="◀️ Отмена", callback_data=WorkspaceCb(action="view", ws_id=ws_id))
        kb.adjust(1)
        who = (f"{others} {plural(others, 'участник потеряет', 'участника потеряют', 'участников потеряют')} "
               "доступ к его ботам и каналам." if others else "Других участников в нём нет.")
        await callback.message.edit_text(
            f"🗑 <b>Удалить пространство «{name}»?</b>\n\n{who}\n\n"
            "Отменить удаление будет нельзя.",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )
        return
    kb.button(text="🚪 Да, покинуть", callback_data=WorkspaceCb(action="leave_yes", ws_id=ws_id))
    kb.button(text="◀️ Отмена", callback_data=WorkspaceCb(action="view", ws_id=ws_id))
    kb.adjust(1)
    await callback.message.edit_text(
        f"🚪 <b>Покинуть пространство «{name}»?</b>\n\n"
        "Вы потеряете доступ к его ботам и каналам. Вернуться можно будет только "
        "по новому приглашению владельца.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(WorkspaceCb.filter(F.action == "leave_yes"))
async def cb_ws_leave_yes(
    callback: CallbackQuery, callback_data: WorkspaceCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    ws = await db.get_workspace(pool, callback_data.ws_id, viewer_id=callback.from_user.id)
    if ws and ws["owner_id"] == callback.from_user.id:
        # владелец сюда попасть не должен: его путь — удаление
        await callback.message.edit_text(
            "⚠️ Владелец не может покинуть своё пространство — его можно только удалить.",
            reply_markup=terminal_kb(back=WorkspaceCb(action="view", ws_id=callback_data.ws_id)),
        )
        return
    await db.delete_workspace_member(pool, callback_data.ws_id, callback.from_user.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ К списку", callback_data=WorkspaceCb(action="menu"))
    await callback.message.edit_text(
        "✅ Вы покинули пространство.", reply_markup=kb.as_markup()
    )


@router.callback_query(WorkspaceCb.filter(F.action == "delete_yes"))
async def cb_ws_delete_yes(
    callback: CallbackQuery, callback_data: WorkspaceCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    ok = await db.delete_workspace(pool, callback_data.ws_id, callback.from_user.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ К списку", callback_data=WorkspaceCb(action="menu"))
    await callback.message.edit_text(
        "✅ Пространство удалено." if ok
        else "⚠️ Пространство уже удалено или вы не его владелец.",
        reply_markup=kb.as_markup(),
    )
