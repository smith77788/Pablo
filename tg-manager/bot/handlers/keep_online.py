"""«Держать в сети» в боте: режимы аккаунта и флота (services/keep_online).

Экран аккаунта — из карточки аккаунта (кнопка «🟢 В сети»): флажки
«Круглосуточно», «Днём», «Вечером», «Смешанный», состояние и причина.
Экран флота — из меню «Мои аккаунты»: выбрать весь флот, пул или проект,
отметить режимы и применить разом.
"""
from __future__ import annotations

import logging
from html import escape

import asyncpg
from aiogram import F, Router
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import AccCb, KeepOnlineCb
from bot.utils.op_helpers import safe_answer, safe_edit
from services import keep_online as ko

router = Router(name="keep_online")
log = logging.getLogger(__name__)

_MODE_KEYS = list(ko.MODES)


def mask_of(modes) -> int:
    """Режимы → битовая маска (для кнопок). ЧИСТАЯ."""
    ms = set(modes or ())
    return sum(1 << i for i, m in enumerate(_MODE_KEYS) if m in ms)


def modes_of(mask: int) -> list[str]:
    """Битовая маска → режимы в каноническом порядке. ЧИСТАЯ."""
    return [m for i, m in enumerate(_MODE_KEYS) if int(mask) >> i & 1]


def card_text(acc: dict, info: dict) -> str:
    """Текст экрана «В сети» аккаунта. ЧИСТАЯ."""
    name = (f"@{acc['username']}" if acc.get("username")
            else acc.get("first_name") or acc.get("phone") or f"#{acc.get('id')}")
    lines = [f"🟢 <b>В сети: {escape(str(name))}</b>", ""]
    lines.append(f"Режим: <b>{escape(info['label'])}</b>")
    lines.append(f"Сейчас: {escape(info['state_title'])}")
    if info.get("note"):
        lines.append(f"<i>{escape(info['note'])}</i>")
    lines += ["", "Отметьте, когда аккаунту быть в сети:"]
    for c in info["choices"]:
        lines.append(f"• <b>{escape(c['title'])}</b> — {escape(c['hint'])}")
    lines += ["", "Время — местное для аккаунта (по стране прокси, без прокси — ваше)."
              " Флуд-паузы, карантин и выключенные аккаунты держатель пропускает сам."]
    return "\n".join(lines)


def card_markup(acc_id: int, modes) -> object:
    kb = InlineKeyboardBuilder()
    ms = set(modes or ())
    for key, title in ko.MODES.items():
        kb.button(text=("✅ " if key in ms else "⬜ ") + title,
                  callback_data=KeepOnlineCb(action="tog", acc_id=acc_id, mode=key))
    if ms:
        kb.button(text="⏹ Выключить", callback_data=KeepOnlineCb(action="off", acc_id=acc_id))
    kb.button(text="◀️ К аккаунту", callback_data=AccCb(action="view", acc_id=acc_id))
    kb.adjust(2, 2, 1, 1)
    return kb.as_markup()


async def _account(pool: asyncpg.Pool, owner_id: int, acc_id: int):
    return await pool.fetchrow(
        "SELECT id, username, first_name, phone, keep_online_modes, keep_online_state, "
        "keep_online_note, keep_online_seen_at FROM tg_accounts WHERE id=$1 AND owner_id=$2",
        acc_id, owner_id)


async def _show_card(callback: CallbackQuery, pool: asyncpg.Pool, acc_id: int) -> None:
    row = await _account(pool, callback.from_user.id, acc_id)
    if not row:
        await safe_answer(callback, "Аккаунт не найден.", show_alert=True)
        return
    info = ko.describe(row)
    await safe_edit(callback, card_text(dict(row), info), reply_markup=card_markup(acc_id, info["modes"]))


@router.callback_query(KeepOnlineCb.filter(F.action == "card"))
async def cb_card(callback: CallbackQuery, callback_data: KeepOnlineCb, pool: asyncpg.Pool) -> None:
    await _show_card(callback, pool, callback_data.acc_id)


@router.callback_query(KeepOnlineCb.filter(F.action.in_({"tog", "off"})))
async def cb_toggle(callback: CallbackQuery, callback_data: KeepOnlineCb, pool: asyncpg.Pool) -> None:
    uid = callback.from_user.id
    row = await _account(pool, uid, callback_data.acc_id)
    if not row:
        await safe_answer(callback, "Аккаунт не найден.", show_alert=True)
        return
    modes = set(ko.normalize_modes(list(row["keep_online_modes"] or [])) or [])
    if callback_data.action == "off":
        modes = set()
    elif callback_data.mode in ko.MODES:
        modes ^= {callback_data.mode}
    else:
        await safe_answer(callback, "Кнопка устарела — откройте карточку аккаунта заново.", show_alert=True)
        return
    picked = [m for m in ko.MODES if m in modes]
    try:
        await ko.set_modes(pool, uid, [callback_data.acc_id], picked)
    except Exception:
        log.exception("keep_online toggle uid=%s acc=%s", uid, callback_data.acc_id)
        await safe_answer(callback, "Не удалось сохранить режим — попробуйте ещё раз.", show_alert=True)
        return
    await _show_card(callback, pool, callback_data.acc_id)


# ── Флот ─────────────────────────────────────────────────────────────────────

_SCOPE_TITLES = {"all": "Весь флот", "pool": "Пул", "project": "Проект"}


async def _group_name(pool: asyncpg.Pool, uid: int, scope: str, gi: int) -> str | None:
    data = await ko.groups(pool, uid)
    items = data["pools" if scope == "pool" else "projects"]
    return items[gi]["name"] if 0 <= gi < len(items) else None


@router.callback_query(KeepOnlineCb.filter(F.action == "fleet"))
async def cb_fleet(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    uid = callback.from_user.id
    on = await pool.fetchval(
        "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND keep_online_modes <> '{}'", uid)
    online = await pool.fetchval(
        "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND keep_online_modes <> '{}' "
        "AND keep_online_state='online'", uid)
    kb = InlineKeyboardBuilder()
    kb.button(text="🌐 Весь флот", callback_data=KeepOnlineCb(action="sel", scope="all"))
    kb.button(text="🏊 По пулу", callback_data=KeepOnlineCb(action="pick", scope="pool"))
    kb.button(text="📁 По проекту", callback_data=KeepOnlineCb(action="pick", scope="project"))
    kb.button(text="◀️ Мои аккаунты", callback_data=AccCb(action="menu"))
    kb.adjust(1, 2, 1)
    text = ("🟢 <b>Онлайн флота</b>\n\n"
            f"Режим включён у аккаунтов: <b>{int(on or 0)}</b>, сейчас в сети: <b>{int(online or 0)}</b>.\n\n"
            "Выберите, кому поставить режим. Одному аккаунту — в его карточке, кнопка «🟢 В сети».")
    await safe_edit(callback, text, reply_markup=kb.as_markup())


@router.callback_query(KeepOnlineCb.filter(F.action == "pick"))
async def cb_pick(callback: CallbackQuery, callback_data: KeepOnlineCb, pool: asyncpg.Pool) -> None:
    scope = callback_data.scope
    if scope not in ("pool", "project"):
        await safe_answer(callback, "Кнопка устарела — откройте «Онлайн флота» заново.", show_alert=True)
        return
    data = await ko.groups(pool, callback.from_user.id)
    items = data["pools" if scope == "pool" else "projects"]
    kb = InlineKeyboardBuilder()
    for i, it in enumerate(items[:40]):
        kb.button(text=f"{it['name'][:40]} · {it['count']}",
                  callback_data=KeepOnlineCb(action="sel", scope=scope, gi=i))
    kb.button(text="◀️ Назад", callback_data=KeepOnlineCb(action="fleet"))
    kb.adjust(1)
    what = "пулов" if scope == "pool" else "проектов"
    text = (f"Выберите {'пул' if scope == 'pool' else 'проект'}:" if items else
            f"У ваших аккаунтов пока нет {what}. Назначить их можно в карточке аккаунта.")
    await safe_edit(callback, text, reply_markup=kb.as_markup())


@router.callback_query(KeepOnlineCb.filter(F.action == "sel"))
async def cb_select_modes(callback: CallbackQuery, callback_data: KeepOnlineCb,
                          pool: asyncpg.Pool) -> None:
    scope, gi, mask = callback_data.scope, callback_data.gi, callback_data.mask
    if scope not in _SCOPE_TITLES:
        await safe_answer(callback, "Кнопка устарела — откройте «Онлайн флота» заново.", show_alert=True)
        return
    target = "весь флот"
    if scope != "all":
        name = await _group_name(pool, callback.from_user.id, scope, gi)
        if name is None:
            await safe_answer(callback, "Список изменился — выберите заново.", show_alert=True)
            return
        target = f"{'пул' if scope == 'pool' else 'проект'} «{escape(name)}»"
    kb = InlineKeyboardBuilder()
    for i, (key, title) in enumerate(ko.MODES.items()):
        on = bool(mask >> i & 1)
        kb.button(text=("✅ " if on else "⬜ ") + title,
                  callback_data=KeepOnlineCb(action="sel", scope=scope, gi=gi, mask=mask ^ (1 << i)))
    picked = modes_of(mask)
    kb.button(text=("✔️ Применить: " + ko.modes_label(picked)) if picked else "⏹ Выключить у всех",
              callback_data=KeepOnlineCb(action="apply", scope=scope, gi=gi, mask=mask))
    kb.button(text="◀️ Назад", callback_data=KeepOnlineCb(action="fleet"))
    kb.adjust(2, 2, 1, 1)
    text = (f"🟢 <b>Режим «в сети»: {target}</b>\n\n"
            "Отметьте режимы и нажмите «Применить». Без отметок — режим выключится.\n"
            "Мёртвые аккаунты (бан, отозванная сессия) не затрагиваются.")
    await safe_edit(callback, text, reply_markup=kb.as_markup())


@router.callback_query(KeepOnlineCb.filter(F.action == "apply"))
async def cb_apply(callback: CallbackQuery, callback_data: KeepOnlineCb, pool: asyncpg.Pool) -> None:
    uid = callback.from_user.id
    scope = callback_data.scope
    if scope not in _SCOPE_TITLES:
        await safe_answer(callback, "Кнопка устарела — откройте «Онлайн флота» заново.", show_alert=True)
        return
    value = None
    if scope != "all":
        value = await _group_name(pool, uid, scope, callback_data.gi)
        if value is None:
            await safe_answer(callback, "Список изменился — выберите заново.", show_alert=True)
            return
    modes = modes_of(callback_data.mask)
    try:
        ids = await ko.resolve_scope(pool, uid, scope, value)
        changed = await ko.set_modes(pool, uid, ids, modes) if ids else 0
    except Exception:
        log.exception("keep_online fleet uid=%s scope=%s", uid, scope)
        await safe_answer(callback, "Не удалось сохранить — попробуйте ещё раз.", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Онлайн флота", callback_data=KeepOnlineCb(action="fleet"))
    kb.button(text="◀️ Мои аккаунты", callback_data=AccCb(action="menu"))
    kb.adjust(1)
    if not ids:
        text = "Под выбор не попал ни один рабочий аккаунт."
    elif modes:
        text = (f"✅ Режим «{escape(ko.modes_label(modes))}» включён у аккаунтов: <b>{changed}</b>.\n"
                "Держатель подключает их по одному, без рывка: на весь флот уходит несколько минут.")
        if changed > ko.max_per_owner():
            text += (f"\nОдновременно держится не больше {ko.max_per_owner()} аккаунтов,"
                     " остальные ждут очереди.")
    else:
        text = f"⏹ Режим «в сети» выключен у аккаунтов: <b>{changed}</b>."
    await safe_edit(callback, text, reply_markup=kb.as_markup())
