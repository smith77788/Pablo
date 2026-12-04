"""Global Presence Factory — guided FSM wizard for worldwide Telegram channel creation."""

from __future__ import annotations
from services.security import safe_csv_writer  # выгрузка без формул

import asyncio
import html
import hashlib
import json
import logging
import random

import asyncpg
from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import BmCb, GeoPresenceCb
from bot.utils.picker_cap import cap_slice as _cap, cap_note_button as _cap_note
from bot.states import GlobalPresenceFSM
from bot.utils.subscription import require_plan, locked_text
from bot.keyboards import subscription_locked_markup
from database import db
from services.geo_data import GEO_PRESETS, parse_custom_geo_list, enrich_geo_list
from services.geo_existing_channels import EXISTING_ROLE
from services.presence_planner import (
    render_pattern,
    estimate_duration_minutes,
)
from services.username_engine import slugify
from services.logger import log_exc_swallow
from services import (
    operation_bus,
    infra_orchestrator,
    intelligence_engine,
    infra_generator,
    avatar_factory,
)
from bot.utils.op_helpers import safe_answer, terminal_kb
from bot.utils.owner_error import owner_error

from bot.utils.op_names import run_status as _run_status  # noqa: E402

log = logging.getLogger(__name__)
from bot.utils.fmt import num_ru  # noqa: E402

router = Router()

_TPL_PAGE_SIZE = 5
_ACC_PAGE_SIZE = 8


# ── Helpers ────────────────────────────────────────────────────────────────


def _presence_role_label(role, default=""):
    if role == EXISTING_ROLE:
        return "Добавленный канал"
    return infra_generator.ROLE_LIBRARY.get(role, {}).get("label", role or default)


def _all_targets_adopted(plan):
    selection = plan.get("geo_selection")
    if isinstance(selection, str):
        try:
            selection = json.loads(selection)
        except ValueError:
            return False
    return isinstance(selection, dict) and selection.get("channel_source") == "existing"


async def _edit(cb: CallbackQuery, text: str, markup=None) -> None:
    try:
        await cb.answer()
    except Exception:
        log.debug(
            "global_presence: callback answer already sent or expired", exc_info=True
        )
    try:
        await cb.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        err_str = str(e).lower()
        if "message is not modified" in err_str:
            return
        if "there is no text in the message to edit" in err_str:
            try:
                await cb.message.edit_caption(caption=text, parse_mode="HTML", reply_markup=markup)
                return
            except Exception as e:
                log.warning("handler error in _edit: %s", e)
        if "message to edit not found" in err_str or "message can't be edited" in err_str:
            await cb.bot.send_message(cb.from_user.id, text, reply_markup=markup, parse_mode="HTML")
        else:
            log.warning("global_presence _edit error: %s", e)


async def _reply(msg: Message, text: str, markup=None) -> None:
    await msg.answer(text, reply_markup=markup, parse_mode="HTML")


def _cancel_kb() -> object:
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    return kb.as_markup()


def _back_cancel_kb(back_action: str, plan_id: int = 0) -> object:
    kb = InlineKeyboardBuilder()
    kb.button(
        text="◀️ Назад", callback_data=GeoPresenceCb(action=back_action, plan_id=plan_id)
    )
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(2)
    return kb.as_markup()


# ── Step 1: Entry / Asset Type ─────────────────────────────────────────────


@router.callback_query(GeoPresenceCb.filter(F.action == "menu"))
async def cb_gp_menu(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    if not await require_plan(pool, callback.from_user.id, "enterprise"):
        await state.clear()
        await safe_answer(callback)
        await callback.message.edit_text(
            locked_text("Гео-сеть — фабрика присутствия", "enterprise"),
            reply_markup=subscription_locked_markup("enterprise", back_callback=BmCb(action="visibility")),
        )
        return
    await safe_answer(callback)
    await state.clear()

    # Show active/recent plans count
    try:
        recent_plans = await db.get_global_presence_plans(
            pool, callback.from_user.id, limit=3
        )
    except Exception:
        log_exc_swallow(log, "cb_gp_menu: get_global_presence_plans failed")
        recent_plans = []
    running_count = sum(1 for p in recent_plans if p["status"] in ("running", "queued"))
    plans_hint = ""
    if running_count:
        plans_hint = f"\n⚡ <b>Активных операций: {running_count}</b> — откройте «📋 Мои планы» ниже\n"
    elif recent_plans:
        last = recent_plans[0]
        status_map = {
            "done": "✅ завершён",
            "failed": "❌ ошибка",
            "cancelled": "🚫 отменён",
            "queued": "⏳ в очереди",
        }
        last_status = status_map.get(last["status"], last["status"])
        plans_hint = f"\n📋 Последний план #{last['id']}: {last_status}\n"
        # Показать причину ошибки, чтобы было понятно что делать
        if last["status"] == "failed":
            reason = None
            try:
                reason = await pool.fetchval(
                    "SELECT error_message FROM global_presence_targets "
                    "WHERE plan_id=$1 AND error_message IS NOT NULL AND error_message<>'' "
                    "ORDER BY id DESC LIMIT 1",
                    last["id"],
                )
            except Exception:
                log_exc_swallow(log, "cb_gp_menu: fetch target error failed")
            if reason:
                plans_hint += f"<i>Причина: {reason[:120]}</i>\n"
            plans_hint += "<i>Частые причины: нет активных аккаунтов с сессией, FloodWait, аккаунт в кулдауне. Откройте «Мои планы» для деталей.</i>\n"

    await state.set_state(GlobalPresenceFSM.choosing_asset_type)
    kb = InlineKeyboardBuilder()
    kb.button(
        text="📡 Каналы", callback_data=GeoPresenceCb(action="asset", item="channel")
    )
    kb.button(
        text="👥 Группы", callback_data=GeoPresenceCb(action="asset", item="group")
    )
    kb.button(
        text="🤖 Боты (BotFather)",
        callback_data=GeoPresenceCb(action="asset", item="bot"),
    )
    kb.button(
        text="📦 Пакет (Канал+Группа)",
        callback_data=GeoPresenceCb(action="asset", item="package"),
    )
    kb.button(
        text="🌐 Полный пакет (К+Г+Б)",
        callback_data=GeoPresenceCb(action="asset", item="full_package"),
    )
    kb.button(
        text="🏗 Своя структура города",
        callback_data=GeoPresenceCb(action="asset", item="custom"),
    )
    if recent_plans:
        kb.button(text="📋 Мои планы", callback_data=GeoPresenceCb(action="plans_list"))
        kb.button(text="🗂 Все объекты", callback_data=GeoPresenceCb(action="objects"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(2, 1, 1, 1, 1, 1)
    await callback.message.edit_text(
        f"🌍 <b>Гео-сеть: создать</b>\n"
        f"{'─' * 28}\n"
        f"Бот <b>создаёт НОВУЮ</b> Telegram-инфраструктуру сразу в сотнях городов — "
        f"каналы, группы и боты с локализованными названиями, юзернейм, "
        f"описаниями и аватарами.\n"
        f"<i>Если нужно объединить уже существующие активы — это «🔗 Связки».</i>\n"
        f"{plans_hint}\n"
        f"<b>Шаг 1 — Что создаём в каждом городе:</b>\n"
        f"📡 <b>Каналы</b> — публичные каналы под каждый город\n"
        f"👥 <b>Группы</b> — супергруппы для обсуждений\n"
        f"🤖 <b>Боты</b> — боты через BotFather (нужны аккаунты)\n"
        f"📦 <b>Пакет</b> — канал <i>и</i> группа на каждый город\n"
        f"🌐 <b>Полный пакет</b> — канал + группа + бот на каждый город\n"
        f"🏗 <b>Своя структура</b> — выбрать тематики: новости, чат, работа, "
        f"афиша, барахолка, недвижимость, авто, услуги…",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


@router.callback_query(
    GeoPresenceCb.filter(F.action == "asset"), GlobalPresenceFSM.choosing_asset_type
)
async def cb_gp_asset(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    asset = callback_data.item or "channel"
    if asset == "custom":
        await safe_answer(callback)
        await state.update_data(asset_type="custom", roles=list(_DEFAULT_ROLES))
        await state.set_state(GlobalPresenceFSM.choosing_structure)
        await _show_structure_step(callback, state)
        return
    if asset not in ("channel", "group", "bot", "package", "full_package"):
        await callback.answer("Неподдерживаемый тип", show_alert=True)
        return
    await safe_answer(callback)
    # Готовый тип — это тоже структура, просто предопределённая: так дальше по
    # флоу работает ОДИН генератор, без второй ветки «старый путь».
    await state.update_data(asset_type=asset, roles=list(ASSET_ROLE_PRESETS[asset]))
    await state.set_state(GlobalPresenceFSM.choosing_template)
    await _show_template_step(callback, state, pool, asset_type=asset, page=0)


# ── Структура города (роли) ─────────────────────────────────────────────────

# Готовые типы разложены в роли: «Пакет» — это новости + чат, «Полный пакет» —
# ещё и бот. Дальше по флоу различий между «готовым типом» и «своей структурой»
# нет, поэтому генератор и предпросмотр одни на всех.
ASSET_ROLE_PRESETS: dict[str, tuple[str, ...]] = {
    "channel": ("news",),
    "group": ("chat",),
    "bot": ("bot",),
    "package": ("news", "chat"),
    "full_package": ("news", "chat", "bot"),
}

_DEFAULT_ROLES: tuple[str, ...] = ("news", "chat")


def _selected_roles(sd: dict) -> list[str]:
    roles = [r for r in (sd.get("roles") or []) if r in infra_generator.ROLE_LIBRARY]
    return roles or list(_DEFAULT_ROLES)


async def _show_structure_step(callback: CallbackQuery, state: FSMContext) -> None:
    sd = await state.get_data()
    selected = _selected_roles(sd)

    kb = InlineKeyboardBuilder()
    for key, spec in infra_generator.ROLE_LIBRARY.items():
        mark = "✅" if key in selected else "⬜"
        type_hint = {"channel": "канал", "group": "группа", "bot": "бот"}.get(
            spec["asset_type"], spec["asset_type"]
        )
        kb.button(
            text=f"{mark} {spec['label']} ({type_hint})",
            callback_data=GeoPresenceCb(action="role_tog", item=key),
        )
    kb.adjust(2)

    presets = InlineKeyboardBuilder()
    for key, preset in infra_generator.STRUCTURE_PRESETS.items():
        presets.button(
            text=preset["label"], callback_data=GeoPresenceCb(action="role_preset", item=key)
        )
    presets.adjust(2)
    kb.attach(presets)

    nav = InlineKeyboardBuilder()
    nav.button(text="➡️ Далее", callback_data=GeoPresenceCb(action="roles_done"))
    nav.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="menu"))
    nav.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    nav.adjust(1, 2)
    kb.attach(nav)

    lines = []
    for role in selected:
        spec = infra_generator.ROLE_LIBRARY[role]
        example = spec["name_patterns"][0].replace("{{CITY_NAME}}", "Самара")
        example = example.replace("{{CITY_LOC}}", "Самаре").replace("{{CITY_GEN}}", "Самары")
        lines.append(f"  • {spec['label']} → <i>{html.escape(example)}</i>")
    structure_text = "\n".join(lines) if lines else "  <i>ничего не выбрано</i>"

    await _edit(
        callback,
        f"🏗 <b>Структура города</b>\n"
        f"{'─' * 28}\n"
        f"Отметьте, какие объекты создать <b>в каждом городе</b>. "
        f"У каждой тематики свои названия, юзернейм и описания — "
        f"их не нужно придумывать.\n\n"
        f"<b>Выбрано ({len(selected)} на город):</b>\n{structure_text}\n\n"
        f"<i>Пример показан для Самары.</i>",
        markup=kb.as_markup(),
    )


@router.callback_query(
    GeoPresenceCb.filter(F.action == "role_tog"), GlobalPresenceFSM.choosing_structure
)
async def cb_gp_role_toggle(
    callback: CallbackQuery, callback_data: GeoPresenceCb, state: FSMContext
) -> None:
    await safe_answer(callback)
    role = callback_data.item or ""
    if role not in infra_generator.ROLE_LIBRARY:
        return
    sd = await state.get_data()
    roles = list(sd.get("roles") or [])
    if role in roles:
        roles.remove(role)
    else:
        roles.append(role)
    await state.update_data(roles=roles)
    await _show_structure_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "role_preset"), GlobalPresenceFSM.choosing_structure
)
async def cb_gp_role_preset(
    callback: CallbackQuery, callback_data: GeoPresenceCb, state: FSMContext
) -> None:
    await safe_answer(callback)
    preset = infra_generator.STRUCTURE_PRESETS.get(callback_data.item or "")
    if not preset:
        return
    await state.update_data(roles=list(preset["roles"]))
    await _show_structure_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "roles_done"), GlobalPresenceFSM.choosing_structure
)
async def cb_gp_roles_done(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    sd = await state.get_data()
    if not [r for r in (sd.get("roles") or []) if r in infra_generator.ROLE_LIBRARY]:
        await callback.answer("⚠️ Выберите хотя бы одну тематику", show_alert=True)
        return
    await safe_answer(callback)
    # Структуру можно править и с экрана предпросмотра — тогда туда и
    # возвращаемся, а не отправляем пользователя заново по всему мастеру.
    if sd.get("geo_list") and sd.get("selected_acc_ids"):
        await state.set_state(GlobalPresenceFSM.previewing)
        await _show_preview(callback, state, pool)
        return
    await state.set_state(GlobalPresenceFSM.choosing_template)
    await _show_template_step(callback, state, pool, asset_type="channel", page=0)


# ── Step 2: Template ────────────────────────────────────────────────────────


async def _show_template_step(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
    asset_type: str = "channel",
    page: int = 0,
) -> None:
    from services.preset_templates import get_presets

    user_id = callback.from_user.id
    offset = page * _TPL_PAGE_SIZE
    try:
        templates = await pool.fetch(
            "SELECT id, name FROM asset_templates WHERE owner_id=$1 AND asset_type=$2 "
            "ORDER BY created_at DESC, id DESC LIMIT $3 OFFSET $4",
            user_id,
            asset_type,
            _TPL_PAGE_SIZE + 1,
            offset,
        )
    except Exception:
        templates = []
    has_more = len(templates) > _TPL_PAGE_SIZE
    templates = templates[:_TPL_PAGE_SIZE]

    kb = InlineKeyboardBuilder()

    # Library presets on first page (top-3)
    lib_count = 0
    if page == 0:
        lib_atype = (
            asset_type if asset_type not in ("package", "full_package") else "channel"
        )
        lib_presets = get_presets(lib_atype)[:10]
        for p in lib_presets:
            kb.button(
                text=f"📚 {p['name'][:28]}",
                callback_data=GeoPresenceCb(
                    action="sel_tpl", item=f"lib__{lib_atype}__{p['id']}"
                ),
            )
        lib_count = len(lib_presets)

    for tpl in templates:
        kb.button(
            text=f"📋 {tpl['name'][:30]}",
            callback_data=GeoPresenceCb(action="sel_tpl", item=str(tpl["id"])),
        )
    kb.adjust(1)

    nav = InlineKeyboardBuilder()
    if page > 0:
        nav.button(
            text="◀️", callback_data=GeoPresenceCb(action="tpl_page", page=page - 1)
        )
    if has_more:
        nav.button(
            text="▶️", callback_data=GeoPresenceCb(action="tpl_page", page=page + 1)
        )
    if page > 0 or has_more:
        nav.adjust(2)
        kb.attach(nav)

    kb.button(text="⏭️ Без шаблона", callback_data=GeoPresenceCb(action="skip_tpl"))
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="menu"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(1)

    user_tpl_count = len(templates) + offset
    header_parts = []
    if lib_count and page == 0:
        header_parts.append(f"📚 Готовых в библиотеке: {lib_count}")
    if user_tpl_count > 0:
        header_parts.append(
            f"📋 Ваших шаблонов: {user_tpl_count}{'+' if has_more else ''}"
        )
    elif page == 0 and not lib_count:
        header_parts.append(
            "📋 Ваших шаблонов: 0 (создайте в /menu → ⚙️ Настройки → 📄 Шаблоны)"
        )
    header = (
        "\n".join(header_parts)
        if header_parts
        else "📚 Доступны готовые шаблоны из библиотеки"
    )

    _asset_label_map = {
        "channel": "канала",
        "group": "группы",
        "bot": "бота",
        "package": "канала/группы",
        "full_package": "канала/группы/бота",
    }
    asset_label = _asset_label_map.get(asset_type, "актива")
    await _edit(
        callback,
        f"🌍 <b>Гео-сеть — фабрика присутствия</b>\n\n"
        f"<b>Шаг 2/8 — Шаблон {asset_label}</b>\n"
        f"Шаблон задаёт описание, аватар и первый пост.\n\n"
        f"{header}",
        markup=kb.as_markup(),
    )


@router.callback_query(
    GeoPresenceCb.filter(F.action == "tpl_page"), GlobalPresenceFSM.choosing_template
)
async def cb_gp_tpl_page(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    sd = await state.get_data()
    asset_type = sd.get("asset_type", "channel")
    await _show_template_step(
        callback, state, pool, asset_type=asset_type, page=callback_data.page
    )


@router.callback_query(
    GeoPresenceCb.filter(F.action == "sel_tpl"), GlobalPresenceFSM.choosing_template
)
async def cb_gp_sel_tpl(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    item = callback_data.item or ""

    if item.startswith("lib__"):
        # Library preset: item = "lib__<atype>__<preset_id>"
        from services.preset_templates import get_preset

        parts = item.split("__", 2)
        if len(parts) != 3:
            await callback.answer("Шаблон не найден", show_alert=True)
            return
        lib_atype, preset_id = parts[1], parts[2]
        preset = get_preset(lib_atype, preset_id)
        if not preset:
            await callback.answer("Шаблон не найден", show_alert=True)
            return
        await safe_answer(callback)
        import json as _json

        await state.update_data(
            template_id=None,
            template_name=preset["name"],
            template_data=_json.dumps(preset["template"]),
        )
    else:
        tpl_id = int(item) if item.isdigit() else 0
        try:
            tpl = await pool.fetchrow(
                "SELECT id, name, template FROM asset_templates WHERE id=$1 AND owner_id=$2",
                tpl_id,
                callback.from_user.id,
            )
        except Exception:
            tpl = None
        if not tpl:
            await callback.answer("Шаблон не найден", show_alert=True)
            return
        await safe_answer(callback)
        await state.update_data(template_id=tpl_id, template_name=tpl["name"])

    await state.set_state(GlobalPresenceFSM.entering_name_pattern)
    await _show_name_pattern_step(callback, state, prefill=None)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "skip_tpl"), GlobalPresenceFSM.choosing_template
)
async def cb_gp_skip_tpl(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    await state.update_data(template_id=None, template_name=None)
    await state.set_state(GlobalPresenceFSM.entering_name_pattern)
    await _show_name_pattern_step(callback, state, prefill=None)


# ── Step 3: Name Pattern ───────────────────────────────────────────────────


async def _show_name_pattern_step(
    callback: CallbackQuery, state: FSMContext, prefill: str | None
) -> None:
    sd = await state.get_data()
    asset_type = sd.get("asset_type", "channel")
    _asset_noun = {
        "channel": "канала",
        "group": "группы",
        "bot": "бота",
        "package": "канала/группы",
        "full_package": "канала/группы/бота",
    }
    asset_noun = _asset_noun.get(asset_type, "актива")
    examples = [
        "Новости {{CITY_NAME}}",
        "Работа в {{CITY_LOC}}",
        "{{CITY_NAME}} • Афиша",
        "Crypto {{CITY}} {{COUNTRY_CODE}}",
    ]
    ex_text = "\n".join(f"  • <code>{e}</code>" for e in examples)
    bot_note = (
        "\n\n💡 <i>Для ботов: название — отображаемое имя в Telegram (не юзернейм).</i>"
        if asset_type in ("bot", "full_package")
        else ""
    )
    roles = _selected_roles(sd)
    lib_preview = []
    for role in roles[:3]:
        spec = infra_generator.ROLE_LIBRARY[role]
        n_names = len(spec["name_patterns"])
        lib_preview.append(f"  • {spec['label']}: {n_names} вариантов названий")
    lib_text = "\n".join(lib_preview)

    kb = InlineKeyboardBuilder()
    # Библиотека — рекомендуемый путь: пул из 5–10 названий на тематику даёт
    # разнообразие, которого один введённый паттерн дать не может физически.
    kb.button(
        text="📚 Взять из библиотеки (рекомендуется)",
        callback_data=GeoPresenceCb(action="use_library"),
    )
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="back_to_tpl"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(1, 2)
    await _edit(
        callback,
        f"🌍 <b>Гео-сеть — фабрика присутствия</b>\n\n"
        f"<b>Шаг — Названия</b>\n\n"
        f"📚 <b>Библиотека тематик</b> подберёт названия сама, разные для "
        f"каждого города:\n{lib_text}\n"
        f"<i>Одинаковые названия на сотнях объектов — первое, по чему сеть "
        f"опознаётся. Библиотека этого избегает.</i>\n\n"
        f"Либо введите <b>свой шаблон</b> для названия {asset_noun}:\n"
        f"  <code>{{{{CITY_NAME}}}}</code> — город на родном языке (Москва, Київ)\n"
        f"  <code>{{{{CITY_GEN}}}}</code> — родительный падеж (Москвы, Самары)\n"
        f"  <code>{{{{CITY_LOC}}}}</code> — предложный падеж (Москве, Самаре)\n"
        f"  <code>{{{{CITY}}}}</code> — город латиницей\n"
        f"  <code>{{{{COUNTRY}}}}</code> / <code>{{{{COUNTRY_CODE}}}}</code> — страна / код\n"
        f"  <code>{{{{CITY_SLUG}}}}</code> — транслит-слаг (для юзернейма)\n"
        f"  <code>{{{{INDEX}}}}</code> — порядковый номер\n\n"
        f"Примеры:\n{ex_text}"
        + bot_note
        + "\n\n"
        + (f"💡 Последний ввод: <code>{prefill}</code>\n\n" if prefill else "")
        + "Введите паттерн:",
        markup=kb.as_markup(),
    )


@router.message(GlobalPresenceFSM.entering_name_pattern)
async def msg_gp_name_pattern(
    message: Message, state: FSMContext, pool: asyncpg.Pool
) -> None:
    pattern = (message.text or "").strip()
    if not pattern:
        await _reply(
            message, "⚠️ Паттерн не может быть пустым. Введите снова:", _cancel_kb()
        )
        return
    if len(pattern) > 200:
        await _reply(
            message,
            "⚠️ Слишком длинный паттерн (макс. 200 символов). Попробуйте короче:",
            _cancel_kb(),
        )
        return

    # Show examples before confirming
    sample_geos = [
        {
            "city": "Berlin",
            "city_slug": "berlin",
            "country": "Germany",
            "country_code": "de",
            "index": 1,
        },
        {
            "city": "Paris",
            "city_slug": "paris",
            "country": "France",
            "country_code": "fr",
            "index": 2,
        },
        {
            "city": "Madrid",
            "city_slug": "madrid",
            "country": "Spain",
            "country_code": "es",
            "index": 3,
        },
    ]
    examples_text = "\n".join(
        f"  📡 <b>{render_pattern(pattern, g)}</b>" for g in sample_geos
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Принять", callback_data=GeoPresenceCb(action="accept_name"))
    kb.button(text="✏️ Изменить", callback_data=GeoPresenceCb(action="retry_name"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(2, 1)

    await state.update_data(name_pattern_pending=pattern)
    await _reply(
        message,
        f"🌍 <b>Предпросмотр паттерна названия</b>\n\n"
        f"Паттерн: <code>{pattern}</code>\n\n"
        f"Примеры:\n{examples_text}\n\n"
        f"Всё верно?",
        markup=kb.as_markup(),
    )


@router.callback_query(
    GeoPresenceCb.filter(F.action == "accept_name"),
    GlobalPresenceFSM.entering_name_pattern,
)
async def cb_gp_accept_name(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    sd = await state.get_data()
    await state.update_data(
        name_pattern=sd.get("name_pattern_pending", ""), name_pattern_pending=None
    )
    await state.set_state(GlobalPresenceFSM.entering_username_pattern)
    await _show_username_pattern_step(callback, state, prefill=None)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "retry_name"),
    GlobalPresenceFSM.entering_name_pattern,
)
async def cb_gp_retry_name(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
) -> None:
    await safe_answer(callback)
    sd = await state.get_data()
    await _show_name_pattern_step(
        callback, state, prefill=sd.get("name_pattern_pending")
    )


# ── Step 4: Username Pattern ────────────────────────────────────────────────


async def _show_username_pattern_step(
    callback: CallbackQuery, state: FSMContext, prefill: str | None
) -> None:
    examples = [
        "crypto_{{CITY_SLUG}}",
        "ai_jobs_{{CITY_SLUG}}",
        "trading_{{COUNTRY_CODE}}_{{CITY_SLUG}}",
        "{{CITY_SLUG}}_news",
    ]
    ex_text = "\n".join(f"  • <code>{e}</code>" for e in examples)
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="retry_name"))
    kb.button(text="⏭️ Без юзернейма", callback_data=GeoPresenceCb(action="skip_uname"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(2, 1)
    await _edit(
        callback,
        f"🌍 <b>Гео-сеть — фабрика присутствия</b>\n\n"
        f"<b>Шаг 4/8 — Паттерн юзернейма</b>\n"
        f"Юзернейм делает канал публичным и находимым.\n"
        f"Правила: 5–32 символа, a-z, 0-9, подчёркивание.\n\n"
        f"Примеры:\n{ex_text}\n\n"
        + (f"💡 Последний ввод: <code>{prefill}</code>\n\n" if prefill else "")
        + "Введите паттерн или пропустите:",
        markup=kb.as_markup(),
    )


@router.message(GlobalPresenceFSM.entering_username_pattern)
async def msg_gp_username_pattern(message: Message, state: FSMContext) -> None:
    pattern = (message.text or "").strip()
    if not pattern:
        await _reply(
            message, "⚠️ Введите паттерн или нажмите «Без юзернейма».", _cancel_kb()
        )
        return

    sample_geos = [
        {
            "city": "Berlin",
            "city_slug": "berlin",
            "country": "Germany",
            "country_code": "de",
            "index": 1,
        },
        {
            "city": "Paris",
            "city_slug": "paris",
            "country": "France",
            "country_code": "fr",
            "index": 2,
        },
        {
            "city": "Madrid",
            "city_slug": "madrid",
            "country": "Spain",
            "country_code": "es",
            "index": 3,
        },
    ]
    examples_text = "\n".join(
        f"  @<b>{slugify(render_pattern(pattern, g))[:32]}</b>" for g in sample_geos
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Принять", callback_data=GeoPresenceCb(action="accept_uname"))
    kb.button(text="✏️ Изменить", callback_data=GeoPresenceCb(action="retry_uname"))
    kb.button(text="⏭️ Без юзернейма", callback_data=GeoPresenceCb(action="skip_uname"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(2, 2)

    await state.update_data(username_pattern_pending=pattern)
    await _reply(
        message,
        f"🌍 <b>Предпросмотр паттерна юзернейма</b>\n\n"
        f"Паттерн: <code>{pattern}</code>\n\n"
        f"Примеры:\n{examples_text}\n\n"
        f"⚠️ Telegram проверяет доступность юзернейма при создании. "
        f"Если занят — система попробует варианты.\n\n"
        f"Всё верно?",
        markup=kb.as_markup(),
    )


@router.callback_query(
    GeoPresenceCb.filter(F.action == "accept_uname"),
    GlobalPresenceFSM.entering_username_pattern,
)
async def cb_gp_accept_uname(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
) -> None:
    await safe_answer(callback)
    sd = await state.get_data()
    await state.update_data(
        username_pattern=sd.get("username_pattern_pending", ""),
        username_pattern_pending=None,
        no_username=False,
    )
    await state.set_state(GlobalPresenceFSM.choosing_geo)
    await _show_geo_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "retry_uname"),
    GlobalPresenceFSM.entering_username_pattern,
)
async def cb_gp_retry_uname(
    callback: CallbackQuery, callback_data: GeoPresenceCb, state: FSMContext
) -> None:
    await safe_answer(callback)
    sd = await state.get_data()
    await _show_username_pattern_step(
        callback, state, prefill=sd.get("username_pattern_pending")
    )


@router.callback_query(GeoPresenceCb.filter(F.action == "skip_uname"))
async def cb_gp_skip_uname(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    # no_username — ОСОЗНАННЫЙ отказ. Пустой username_pattern сам по себе
    # означает «возьми шаблоны из библиотеки», поэтому нужен отдельный флаг:
    # иначе «Без username» молча выдавал бы имена из библиотеки тематики.
    await state.update_data(
        username_pattern=None, username_pattern_pending=None, no_username=True
    )
    await state.set_state(GlobalPresenceFSM.choosing_geo)
    await _show_geo_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "use_library"),
    GlobalPresenceFSM.entering_name_pattern,
)
async def cb_gp_use_library(callback: CallbackQuery, state: FSMContext) -> None:
    """Пулы названий/username/описаний берутся из библиотеки выбранных тематик.

    Пустые пулы = сигнал генератору «используй библиотечные», поэтому здесь
    достаточно их обнулить и пропустить оба шага ручного ввода.
    """
    await safe_answer(callback)
    await state.update_data(
        name_pattern=None,
        username_pattern=None,
        name_pattern_pending=None,
        username_pattern_pending=None,
        no_username=False,
        use_library=True,
    )
    await state.set_state(GlobalPresenceFSM.choosing_geo)
    await _show_geo_step(callback, state)


# ── Уровни географии ───────────────────────────────────────────────────────


def _selected_levels(sd: dict) -> list[str]:
    levels = [lv for lv in (sd.get("levels") or []) if lv in infra_generator.LEVELS]
    return levels or [infra_generator.LEVEL_CITY]


async def _show_levels_step(callback: CallbackQuery, state: FSMContext) -> None:
    sd = await state.get_data()
    selected = _selected_levels(sd)
    geo_list = sd.get("geo_list") or []
    roles = _selected_roles(sd)

    # Показываем реальное число объектов на каждом уровне — «сколько это будет»
    # должно быть видно ДО запуска, а не выясняться в процессе.
    counts = {}
    for lv in infra_generator.LEVELS:
        nodes = infra_generator.expand_geo_levels(geo_list, [lv])
        counts[lv] = len(nodes) * len(roles)

    kb = InlineKeyboardBuilder()
    for key, spec in infra_generator.LEVELS.items():
        mark = "✅" if key in selected else "⬜"
        kb.button(
            text=f"{mark} {spec['label']} — {counts.get(key, 0)} шт.",
            callback_data=GeoPresenceCb(action="lvl_tog", item=key),
        )
    kb.button(text="➡️ Далее", callback_data=GeoPresenceCb(action="lvl_done"))
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="back_to_geo"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(1, 1, 1, 1, 2)

    total = sum(counts.get(lv, 0) for lv in selected)
    await _edit(
        callback,
        f"🗺 <b>Уровни присутствия</b>\n"
        f"{'─' * 28}\n"
        f"Объекты можно создать не только по городам, но и «зонтиками» "
        f"над ними:\n\n"
        f"🏛 <b>Федеральный</b> — один объект на страну\n"
        f"🗺 <b>Региональный</b> — один на область/край\n"
        f"🏙 <b>Городской</b> — на каждый город\n\n"
        f"<i>Регионы берутся из гео-данных; у городов без указанного региона "
        f"региональный уровень пропускается.</i>\n\n"
        f"<b>Итого к созданию: {total}</b>",
        markup=kb.as_markup(),
    )


@router.callback_query(
    GeoPresenceCb.filter(F.action == "lvl_tog"), GlobalPresenceFSM.choosing_levels
)
async def cb_gp_level_toggle(
    callback: CallbackQuery, callback_data: GeoPresenceCb, state: FSMContext
) -> None:
    await safe_answer(callback)
    lv = callback_data.item or ""
    if lv not in infra_generator.LEVELS:
        return
    sd = await state.get_data()
    levels = list(sd.get("levels") or [infra_generator.LEVEL_CITY])
    if lv in levels:
        levels.remove(lv)
    else:
        levels.append(lv)
    await state.update_data(levels=levels)
    await _show_levels_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "lvl_done"), GlobalPresenceFSM.choosing_levels
)
async def cb_gp_levels_done(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    sd = await state.get_data()
    if not [lv for lv in (sd.get("levels") or []) if lv in infra_generator.LEVELS]:
        await callback.answer("⚠️ Выберите хотя бы один уровень", show_alert=True)
        return
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.previewing)
    await _show_preview(callback, state, pool)


# ── Стиль аватаров ─────────────────────────────────────────────────────────


async def _show_avatar_step(callback: CallbackQuery, state: FSMContext) -> None:
    sd = await state.get_data()
    current = sd.get("avatar_style") or avatar_factory.DEFAULT_STYLE

    kb = InlineKeyboardBuilder()
    for key, spec in avatar_factory.AVATAR_STYLES.items():
        mark = "✅" if key == current else "⬜"
        kb.button(
            text=f"{mark} {spec['label']}",
            callback_data=GeoPresenceCb(action="av_style", item=key),
        )
    kb.adjust(2)
    nav = InlineKeyboardBuilder()
    nav.button(text="👁 Показать примеры", callback_data=GeoPresenceCb(action="av_preview"))
    nav.button(text="🚫 Без аватаров", callback_data=GeoPresenceCb(action="av_style", item="none"))
    nav.button(text="◀️ К предпросмотру", callback_data=GeoPresenceCb(action="back_to_preview"))
    nav.adjust(1)
    kb.attach(nav)

    if current == "none":
        note = (
            "⚠️ <b>Без аватаров.</b> Канал без фото Telegram считает заготовкой: "
            "хуже ранжируется и чаще ловит ограничения."
        )
    else:
        space = avatar_factory.variant_space(current)
        note = f"Комбинаций в этом стиле: <b>{num_ru(space)}</b>".replace(",", " ")

    font_warn = (
        ""
        if avatar_factory.fonts_available()
        else "\n\n⚠️ <i>В системе нет шрифтов — инициалы на аватаре будут нечитаемы. "
        "Сообщите администратору.</i>"
    )

    await _edit(
        callback,
        f"🖼 <b>Аватары</b>\n"
        f"{'─' * 28}\n"
        f"Каждый объект получит <b>свою</b> картинку в едином стиле проекта. "
        f"Одинаковый аватар на сотнях каналов ищется по хешу изображения и "
        f"выдаёт всю сеть разом.\n\n"
        f"{note}{font_warn}",
        markup=kb.as_markup(),
    )


@router.callback_query(
    GeoPresenceCb.filter(F.action == "av_style"), GlobalPresenceFSM.choosing_avatar
)
async def cb_gp_avatar_style(
    callback: CallbackQuery, callback_data: GeoPresenceCb, state: FSMContext
) -> None:
    await safe_answer(callback)
    style = callback_data.item or avatar_factory.DEFAULT_STYLE
    if style != "none" and style not in avatar_factory.AVATAR_STYLES:
        style = avatar_factory.DEFAULT_STYLE
    await state.update_data(avatar_style=style)
    await _show_avatar_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "av_preview"), GlobalPresenceFSM.choosing_avatar
)
async def cb_gp_avatar_preview(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    """Контактный лист аватаров: пользователь видит разнообразие до запуска."""
    await safe_answer(callback)
    sd = await state.get_data()
    style = sd.get("avatar_style") or avatar_factory.DEFAULT_STYLE
    if style == "none":
        await callback.answer("Аватары отключены", show_alert=True)
        return

    try:
        targets = await _generate_targets(sd, pool, callback.from_user.id)
    except Exception:
        log_exc_swallow(log, "cb_gp_avatar_preview: сборка целей не удалась")
        targets = []
    if not targets:
        await callback.answer(
            "Сначала выберите географию — примеры строятся по реальным городам",
            show_alert=True,
        )
        return

    sample = targets[:8]
    try:
        sheet = await asyncio.to_thread(
            avatar_factory.generate_preview_sheet,
            [t["avatar_seed"] for t in sample],
            [t["planned_name"] for t in sample],
            style=style,
            cell=180,
        )
    except Exception as exc:
        log.warning("global_presence: не удалось построить лист аватаров: %s", exc)
        await callback.answer("Не удалось построить примеры", show_alert=True)
        return

    from aiogram.types import BufferedInputFile

    caption_names = "\n".join(f"  • {html.escape(t['planned_name'])}" for t in sample[:8])
    try:
        await callback.message.answer_photo(
            BufferedInputFile(sheet, filename="avatars.png"),
            caption=f"🖼 <b>Примеры аватаров</b> (стиль: "
            f"{avatar_factory.AVATAR_STYLES[style]['label']})\n\n{caption_names}\n\n"
            f"<i>Именно эти картинки и встанут на объекты — генерация "
            f"детерминирована.</i>",
            parse_mode="HTML",
        )
    except Exception as exc:
        log.warning("global_presence: отправка листа аватаров не удалась: %s", exc)
        await callback.answer("Не удалось отправить примеры", show_alert=True)


# ── Step 5: Geo Selection ──────────────────────────────────────────────────


_GEO_PAGE_SIZE = 12
_GEO_MAX_SELECTION = 500
_GEO_SEARCH_STATE = "GlobalPresenceFSM:searching_geo"


async def _show_geo_step(callback: CallbackQuery, state: FSMContext, page: int = 0) -> None:
    presets = list(GEO_PRESETS.items())
    page = max(0, min(page, (len(presets) - 1) // _GEO_PAGE_SIZE))
    kb = InlineKeyboardBuilder()
    for key, preset in presets[page * _GEO_PAGE_SIZE:(page + 1) * _GEO_PAGE_SIZE]:
        kb.button(text=f"{preset['label']} ({preset['count']})",
                  callback_data=GeoPresenceCb(action="geo", item=key))
    if page:
        kb.button(text="⬅️ Страны", callback_data=GeoPresenceCb(action="geo_page", page=page - 1))
    if (page + 1) * _GEO_PAGE_SIZE < len(presets):
        kb.button(text="Страны ➡️", callback_data=GeoPresenceCb(action="geo_page", page=page + 1))
    kb.button(text="✏️ Ввести города вручную", callback_data=GeoPresenceCb(action="geo_custom"))
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="back_to_uname"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(1)
    await _edit(callback, "🌍 <b>Шаг 5/8 — География</b>\n\n"
                f"Выберите подборку или страну. Страница {page + 1}/{(len(presets) - 1) // _GEO_PAGE_SIZE + 1}.\n"
                "Затем найдите и отметьте нужные города.", markup=kb.as_markup())


@router.callback_query(GeoPresenceCb.filter(F.action == "geo_page"), GlobalPresenceFSM.choosing_geo)
async def cb_gp_geo_page(callback: CallbackQuery, callback_data: GeoPresenceCb, state: FSMContext) -> None:
    await _show_geo_step(callback, state, callback_data.page)


def _geo_city_token(city: dict) -> str:
    identity = str(city.get("city_id") or city.get("city_slug") or "")
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


async def _geo_city_view(state: FSMContext, page: int = 0) -> tuple[str, object]:
    from services.geo_data import query_preset_cities
    sd = await state.get_data()
    key = sd.get("geo_preset", "")
    result = await asyncio.to_thread(query_preset_cities, key,
        search=sd.get("geo_search", ""), min_population=sd.get("geo_min_population", 0),
        offset=max(0, page) * _GEO_PAGE_SIZE, limit=_GEO_PAGE_SIZE)
    cities = result["cities"]
    selected = sd.get("geo_list") or []
    ids = {c.get("city_id") or c.get("city_slug") for c in selected}
    await state.update_data(geo_page=page, geo_page_cities=cities)
    kb = InlineKeyboardBuilder()
    for city in cities:
        checked = (city.get("city_id") or city.get("city_slug")) in ids
        label = city.get("city_native") or city.get("city") or "Город"
        region = city.get("region_native") or city.get("region")
        if region:
            label += f" · {region}"
        kb.button(text=f"{'✅' if checked else '▫️'} {label}"[:100],
                  callback_data=GeoPresenceCb(action="city_pick", item=_geo_city_token(city), page=page))
    if page:
        kb.button(text="⬅️ Города", callback_data=GeoPresenceCb(action="city_page", page=page - 1))
    if result.get("next_offset") is not None:
        kb.button(text="Города ➡️", callback_data=GeoPresenceCb(action="city_page", page=page + 1))
    kb.button(text="🔎 Найти город или регион", callback_data=GeoPresenceCb(action="city_search"))
    kb.button(text="👥 Размер города", callback_data=GeoPresenceCb(action="city_size"))
    if 0 < result["total"] <= _GEO_MAX_SELECTION:
        kb.button(text=f"✅ Выбрать все найденные ({result['total']})", callback_data=GeoPresenceCb(action="city_all"))
    kb.button(text=f"Продолжить ({len(selected)}) ➡️", callback_data=GeoPresenceCb(action="city_done"))
    kb.button(text="🧹 Сбросить выбор", callback_data=GeoPresenceCb(action="city_clear"))
    kb.button(text="◀️ Страны и подборки", callback_data=GeoPresenceCb(action="back_to_geo"))
    kb.adjust(1)
    search = html.escape(sd.get("geo_search", "") or "без поиска")
    minimum = sd.get("geo_min_population", 0)
    text = (f"🌍 <b>{html.escape(GEO_PRESETS[key]['label'])}</b>\n"
            f"Найдено: <b>{result['total']}</b> · выбрано: <b>{len(selected)}</b>\n"
            f"Поиск: {search} · население от {num_ru(minimum)}\n\n"
            "Отметьте города. Поиск понимает названия городов и регионов. "
            "Выбор сохраняется при смене поиска и страниц.\n"
            "За один проект можно выбрать до 500 городов. "
            "Города без данных о населении видны при пороге 0.")
    return text, kb.as_markup()


async def _show_geo_cities(callback: CallbackQuery, state: FSMContext, page: int = 0) -> None:
    text, markup = await _geo_city_view(state, page)
    await _edit(callback, text, markup=markup)


@router.callback_query(GeoPresenceCb.filter(F.action == "geo"), GlobalPresenceFSM.choosing_geo)
async def cb_gp_geo_preset(callback: CallbackQuery, callback_data: GeoPresenceCb,
                           state: FSMContext, pool: asyncpg.Pool) -> None:
    key = callback_data.item or ""
    if key not in GEO_PRESETS:
        await callback.answer("Подборка не найдена", show_alert=True)
        return
    await state.update_data(geo_preset=key, geo_list=[], geo_search="", geo_min_population=0)
    await _show_geo_cities(callback, state)


@router.callback_query(GeoPresenceCb.filter(
        (F.action == "city_page") | (F.action == "city_pick") | (F.action == "city_clear")
        | (F.action == "city_all") | (F.action == "city_done")
        | (F.action == "city_search") | (F.action == "city_size")
    ), GlobalPresenceFSM.choosing_geo)
async def cb_gp_city_select(callback: CallbackQuery, callback_data: GeoPresenceCb,
                            state: FSMContext, pool: asyncpg.Pool) -> None:
    sd = await state.get_data()
    action = callback_data.action
    selected = list(sd.get("geo_list") or [])
    if action == "city_search":
        await state.set_state(_GEO_SEARCH_STATE)
        await _edit(callback, "🔎 Введите название города или региона.\n"
                    "Отправьте «все», чтобы убрать поиск.", markup=_cancel_kb())
        return
    if action == "city_size":
        await _show_pop_filter_step(callback, state)
        return
    if action == "city_done":
        if not selected:
            await callback.answer("Сначала выберите хотя бы один город", show_alert=True)
            return
        await state.set_state(GlobalPresenceFSM.choosing_accounts)
        await _show_accounts_step(callback, state, pool, page=0)
        return
    if action == "city_clear":
        selected = []
    elif action == "city_pick":
        try:
            city = next(c for c in sd["geo_page_cities"] if _geo_city_token(c) == callback_data.item)
        except (StopIteration, KeyError):
            await callback.answer("Страница устарела — откройте её заново", show_alert=True)
            return
        ident = city.get("city_id") or city.get("city_slug")
        if any((c.get("city_id") or c.get("city_slug")) == ident for c in selected):
            selected = [c for c in selected if (c.get("city_id") or c.get("city_slug")) != ident]
        elif len(selected) >= _GEO_MAX_SELECTION:
            await callback.answer("Уже выбрано 500 городов. Уберите лишние.", show_alert=True)
            return
        else:
            selected.append(city)
    elif action == "city_all":
        from services.geo_data import query_preset_cities
        result = await asyncio.to_thread(query_preset_cities, sd["geo_preset"],
            search=sd.get("geo_search", ""), min_population=sd.get("geo_min_population", 0),
            limit=_GEO_MAX_SELECTION)
        merged = {(c.get("city_id") or c.get("city_slug")): c for c in selected + result["cities"]}
        if result["total"] > _GEO_MAX_SELECTION or len(merged) > _GEO_MAX_SELECTION:
            await callback.answer(f"Найдено {result['total']} городов. Уточните поиск: максимум 500.", show_alert=True)
            return
        selected = list(merged.values())
    await state.update_data(geo_list=selected)
    await _show_geo_cities(callback, state, callback_data.page if action == "city_page" else sd.get("geo_page", 0))


@router.message(StateFilter(_GEO_SEARCH_STATE), F.text)
async def msg_gp_geo_search(message: Message, state: FSMContext) -> None:
    search = (message.text or "").strip()[:120]
    await state.update_data(geo_search="" if search.casefold() == "все" else search)
    await state.set_state(GlobalPresenceFSM.choosing_geo)
    text, markup = await _geo_city_view(state)
    await _reply(message, text, markup)


async def _show_pop_filter_step(callback: CallbackQuery, state: FSMContext) -> None:
    """Фильтр по населению для пресета с данными о населении."""
    sd = await state.get_data()
    preset = GEO_PRESETS.get(sd.get("geo_preset", ""), {})
    thresholds = [("Все города", 0), ("От 1 млн", 1_000_000), ("От 500 тыс", 500_000),
                  ("От 100 тыс", 100_000), ("От 50 тыс", 50_000), ("От 10 тыс", 10_000), ("От 1 тыс", 1_000)]
    kb = InlineKeyboardBuilder()
    for label, threshold in thresholds:
        kb.button(text=label,
                  callback_data=GeoPresenceCb(action="pop", item=str(threshold)))
    cities = sd.get("geo_list") or []
    if 0 < len(cities) <= _GEO_MAX_SELECTION:
        from services.geo_data import federal_district, city_districts
        if any(federal_district(c.get("region", "")) for c in cities):
            kb.button(text="🗂 ФО среди выбранных городов", callback_data=GeoPresenceCb(action="districts"))
        if any(city_districts(c.get("city_slug", "")) for c in cities):
            kb.button(text="🏘 Разбить выбранные на районы", callback_data=GeoPresenceCb(action="split_dist"))
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="back_to_geo"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(1)
    await _edit(
        callback,
        "🌍 <b>Гео-сеть — фабрика присутствия</b>\n\n"
        f"<b>Шаг 5/8 — Уточнение географии</b>\n"
        f"Пресет: <b>{html.escape(preset.get('label', ''))}</b>\n\n"
        "Укажите минимальное население для списка городов. "
        "Города без данных о населении остаются только в «Все города».\n\n"
        f"Выбрано городов: <b>{len(cities)}</b>. "
        "Федеральные округа и разбиение на районы применяются только к выбранным городам. "
        "Сначала отметьте нужные города в каталоге.",
        markup=kb.as_markup(),
    )


def _sorted_districts(cities: list[dict]) -> list[str]:
    """Стабильный порядок федеральных округов пресета (для индексации в callback)."""
    from services.geo_data import group_by_federal_district
    return sorted(group_by_federal_district(cities).keys())


async def _show_district_step(callback: CallbackQuery, state: FSMContext) -> None:
    from services.geo_data import group_by_federal_district
    sd = await state.get_data()
    cities = sd.get("geo_list") or []
    if not cities or len(cities) > _GEO_MAX_SELECTION:
        await callback.answer("Сначала выберите от 1 до 500 городов в каталоге", show_alert=True)
        return
    tree = group_by_federal_district(cities)
    districts = sorted(tree.keys())
    kb = InlineKeyboardBuilder()
    for i, d in enumerate(districts):
        n = sum(len(v) for v in tree[d].values())
        kb.button(text=f"{d} ({n})", callback_data=GeoPresenceCb(action="district", item=str(i)))
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="back_to_pop"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(1)
    await _edit(
        callback,
        "🌍 <b>Гео-сеть — фабрика присутствия</b>\n\n"
        "<b>Шаг 5/8 — Федеральный округ</b>\n\n"
        "Выберите округ — останутся только отмеченные вами города этого округа:",
        markup=kb.as_markup(),
    )


@router.callback_query(
    GeoPresenceCb.filter(F.action == "districts"), GlobalPresenceFSM.choosing_geo
)
async def cb_gp_districts(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await _show_district_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "district"), GlobalPresenceFSM.choosing_geo
)
async def cb_gp_district_pick(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    from services.geo_data import group_by_federal_district
    sd = await state.get_data()
    cities = sd.get("geo_list") or []
    if not cities or len(cities) > _GEO_MAX_SELECTION:
        await callback.answer("Сначала выберите от 1 до 500 городов в каталоге", show_alert=True)
        return
    tree = group_by_federal_district(cities)
    districts = sorted(tree)
    try:
        index = int(callback_data.item or -1)
        if index < 0:
            raise IndexError
        picked = districts[index]
    except (TypeError, ValueError, IndexError):
        await callback.answer("Округ не найден", show_alert=True)
        return
    filtered = [c for region in tree[picked].values() for c in region]
    if not filtered:
        await callback.answer("В округе нет городов", show_alert=True)
        return
    if len(filtered) > _GEO_MAX_SELECTION:
        await callback.answer("Больше 500 городов. Уточните поиск или выберите города вручную.", show_alert=True)
        return
    await state.update_data(geo_list=filtered)
    await state.set_state(GlobalPresenceFSM.choosing_accounts)
    await _show_accounts_step(callback, state, pool, page=0)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "back_to_pop"), GlobalPresenceFSM.choosing_geo
)
async def cb_gp_back_to_pop(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await _show_pop_filter_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "split_dist"), GlobalPresenceFSM.choosing_geo
)
async def cb_gp_split_districts(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    """Развернуть только выбранные города во внутригородские районы."""
    await safe_answer(callback)
    from services.geo_data import expand_city_to_districts
    sd = await state.get_data()
    cities = sd.get("geo_list") or []
    if not cities or len(cities) > _GEO_MAX_SELECTION:
        await callback.answer("Сначала выберите от 1 до 500 городов в каталоге", show_alert=True)
        return
    expanded: list[dict] = []
    for c in cities:
        expanded.extend(expand_city_to_districts(c))
    if not expanded:
        await callback.answer("Нет городов для разбиения", show_alert=True)
        return
    if len(expanded) > _GEO_MAX_SELECTION:
        await callback.answer("Больше 500 городов. Уточните поиск или выберите города вручную.", show_alert=True)
        return
    await state.update_data(geo_list=expanded)
    await state.set_state(GlobalPresenceFSM.choosing_accounts)
    await _show_accounts_step(callback, state, pool, page=0)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "pop"), GlobalPresenceFSM.choosing_geo
)
async def cb_gp_pop_filter(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    try:
        thr = int(callback_data.item or 0)
    except (TypeError, ValueError):
        thr = 0
    await state.update_data(geo_min_population=max(0, thr))
    await _show_geo_cities(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "back_to_geo"), GlobalPresenceFSM.choosing_geo
)
async def cb_gp_back_to_geo(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await _show_geo_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "geo_custom"), GlobalPresenceFSM.choosing_geo
)
async def cb_gp_geo_custom(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.entering_custom_geo)
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="back_to_geo"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(2)
    await _edit(
        callback,
        "🌍 <b>Гео-сеть — фабрика присутствия</b>\n\n"
        "<b>Шаг 5/8 — Кастомные города</b>\n\n"
        "Введите города, по одному на строку:\n"
        "<code>Berlin\nParis\nMadrid\nTokyo</code>\n\n"
        "Или с деталями через запятую:\n"
        "<code>Berlin, Germany, de</code>\n\n"
        "📎 <b>Или загрузите CSV-файл</b> с городами.\n"
        "Формат: <code>город, страна, код, область, язык, часовой пояс</code> "
        "(последние 3 колонки необязательны).",
        markup=kb.as_markup(),
    )



async def _parse_geo_csv_bytes(raw: bytes) -> list[dict] | None:
    """Parse CSV bytes → list of geo dicts. Returns None on decode error."""
    import csv
    import io

    for enc in ("utf-8-sig", "utf-8", "cp1251", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        return None

    # Try to detect delimiter
    sample = text[:2000]
    delimiter = "," if sample.count(",") >= sample.count(";") else ";"
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows: list[list[str]] = []
    for row in reader:
        if not row:
            continue
        # Skip header rows
        first = row[0].strip().lower()
        if first in ("city", "город", "місто", "name", "название", "назва", "#", ""):
            continue
        rows.append([c.strip() for c in row[:6]])
    if not rows:
        return None
    normalized = io.StringIO()
    csv.writer(normalized).writerows(rows)
    return parse_custom_geo_list(normalized.getvalue())


@router.message(GlobalPresenceFSM.entering_custom_geo, F.document)
async def msg_gp_custom_geo_file(
    message: Message,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    """Handle CSV / TXT file upload for city list."""
    doc = message.document
    if not doc:
        await _reply(message, "⚠️ Документ не получен.", _cancel_kb())
        return
    filename = (doc.file_name or "").lower()
    if not (filename.endswith(".csv") or filename.endswith(".txt")):
        await _reply(
            message, "⚠️ Поддерживаются только .csv и .txt файлы.", _cancel_kb()
        )
        return
    if doc.file_size and doc.file_size > 512_000:
        await _reply(message, "⚠️ Файл слишком большой (максимум 512 КБ).", _cancel_kb())
        return

    wait_msg = await message.answer("⏳ Читаю файл…")
    try:
        file = await message.bot.get_file(doc.file_id)
        raw = await message.bot.download_file(file.file_path)
        content = raw.read() if hasattr(raw, "read") else bytes(raw)
    except Exception as e:
        await wait_msg.delete()
        await _reply(message, f"⚠️ Не удалось скачать файл: {owner_error(e)}", _cancel_kb())
        return

    await wait_msg.delete()

    if filename.endswith(".csv"):
        geo_list = await _parse_geo_csv_bytes(content)
    else:
        try:
            text = content.decode("utf-8-sig", errors="replace")
        except Exception:
            text = content.decode("latin-1", errors="replace")
        geo_list = parse_custom_geo_list(text)

    if not geo_list:
        await _reply(
            message,
            "⚠️ Не удалось распознать города из файла.\n\n"
            "Ожидаемый формат (одна строка = один город):\n"
            "<code>Berlin, Germany, de\nParis, France, fr</code>",
            _cancel_kb(),
        )
        return

    await state.update_data(geo_preset="custom", geo_list=geo_list)
    await state.set_state(GlobalPresenceFSM.choosing_accounts)

    await message.answer(
        f"✅ <b>Загружено {len(geo_list)} городов из файла</b>\n"
        f"Первые 5: {', '.join(g['city'] for g in geo_list[:5])}{'…' if len(geo_list) > 5 else ''}",
        parse_mode="HTML",
        reply_markup=terminal_kb(),
    )

    _msg = message

    class FakeCallback:
        from_user = _msg.from_user
        message = _msg

        async def answer(self, *a, **kw):
            pass

    await _show_accounts_step(
        FakeCallback(), state, pool, page=0, send_new=True, original_message=message
    )


@router.message(GlobalPresenceFSM.entering_custom_geo)
async def msg_gp_custom_geo(
    message: Message,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    text = (message.text or "").strip()
    if not text:
        await _reply(message, "⚠️ Введите хотя бы один город.", _cancel_kb())
        return
    geo_list = parse_custom_geo_list(text)
    if not geo_list:
        await _reply(
            message,
            "⚠️ Не удалось распознать ни одного города. Введите снова.",
            _cancel_kb(),
        )
        return
    await state.update_data(geo_preset="custom", geo_list=geo_list)
    await state.set_state(GlobalPresenceFSM.choosing_accounts)

    _msg = message

    class FakeCallback:
        from_user = _msg.from_user
        message = _msg

        async def answer(self, *a, **kw):
            pass

    await _show_accounts_step(
        FakeCallback(), state, pool, page=0, send_new=True, original_message=message
    )


# ── Step 6: Account Selection ──────────────────────────────────────────────


async def _show_accounts_step(
    callback,
    state: FSMContext,
    pool: asyncpg.Pool,
    page: int = 0,
    send_new: bool = False,
    original_message: Message | None = None,
) -> None:
    user_id = callback.from_user.id
    sd = await state.get_data()
    selected_ids: list[int] = sd.get("selected_acc_ids") or []

    offset = page * _ACC_PAGE_SIZE
    try:
        accounts = await pool.fetch(
            "SELECT id, phone, trust_score, is_active FROM tg_accounts "
            "WHERE owner_id=$1 AND is_active=TRUE "
            "ORDER BY trust_score DESC NULLS LAST, id DESC LIMIT $2 OFFSET $3",
            user_id,
            _ACC_PAGE_SIZE + 1,
            offset,
        )
    except Exception:
        log_exc_swallow(log, "_show_accounts_step: pool.fetch failed")
        accounts = []
    has_more = len(accounts) > _ACC_PAGE_SIZE
    accounts = accounts[:_ACC_PAGE_SIZE]

    geo_preset = sd.get("geo_preset", "—")
    geo_label = GEO_PRESETS.get(geo_preset, {}).get("label", geo_preset)
    geo_list = sd.get("geo_list") or []
    n_cities = len(geo_list)

    # No accounts — show a clear message with instructions
    if not accounts and page == 0:
        no_acc_kb = InlineKeyboardBuilder()
        no_acc_kb.button(
            text="◀️ Назад к гео", callback_data=GeoPresenceCb(action="back_to_geo")
        )
        no_acc_kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
        no_acc_kb.adjust(1)
        no_acc_text = (
            f"🌍 <b>Гео-сеть — фабрика присутствия</b>\n\n"
            f"<b>Шаг 6/8 — Аккаунты</b>\n\n"
            f"⚠️ <b>У вас нет активных аккаунтов</b>\n\n"
            f"Для запуска гео-сети необходимо добавить хотя бы один аккаунт "
            f"в разделе <b>/menu → 🏗 Активы & Сети → 📱 TG-аккаунты</b>.\n\n"
            f"📍 Гео: {geo_label} ({n_cities} городов) — настроено\n\n"
            f"Добавьте аккаунт и вернитесь сюда."
        )
        if send_new and original_message:
            await original_message.answer(
                no_acc_text, reply_markup=no_acc_kb.as_markup(), parse_mode="HTML"
            )
        elif hasattr(callback, "message") and callback.message:
            try:
                await callback.message.edit_text(
                    no_acc_text, reply_markup=no_acc_kb.as_markup(), parse_mode="HTML"
                )
            except Exception as _ea:
                _eas = str(_ea).lower()
                if "message to edit not found" in _eas or "message can't be edited" in _eas:
                    if hasattr(callback, "bot") and callback.bot is not None:
                        await callback.bot.send_message(
                            callback.from_user.id, no_acc_text,
                            reply_markup=no_acc_kb.as_markup(), parse_mode="HTML"
                        )
                    else:
                        log.warning("global_presence: no bot on callback, cannot send fallback")
                elif "message is not modified" not in _eas:
                    log.warning("global_presence acc fallback edit error: %s", _ea)
        return

    kb = InlineKeyboardBuilder()
    _shown = _cap(accounts)
    for acc in _shown:
        check = "✅" if acc["id"] in selected_ids else "⬜"
        trust = (
            f" ({acc['trust_score']:.0f}%)"
            if acc.get("trust_score") is not None
            else ""
        )
        kb.button(
            text=f"{check} {acc['phone']}{trust}",
            callback_data=GeoPresenceCb(action="acc_tog", item=str(acc["id"])),
        )
    _cap_note(kb, accounts, _shown)
    kb.adjust(1)

    nav = InlineKeyboardBuilder()
    if page > 0:
        nav.button(
            text="◀️", callback_data=GeoPresenceCb(action="acc_page", page=page - 1)
        )
    if has_more:
        nav.button(
            text="▶️", callback_data=GeoPresenceCb(action="acc_page", page=page + 1)
        )
    if page > 0 or has_more:
        nav.adjust(2)
        kb.attach(nav)

    action_row = InlineKeyboardBuilder()
    action_row.button(text="✅ Все", callback_data=GeoPresenceCb(action="acc_all"))
    action_row.button(
        text="🗑️ Сбросить", callback_data=GeoPresenceCb(action="acc_clear")
    )
    action_row.adjust(2)
    kb.attach(action_row)

    done_row = InlineKeyboardBuilder()
    sel_count = len(selected_ids)
    done_text = f"➡️ Далее ({sel_count} акк.)" if sel_count else "➡️ Далее"
    done_row.button(text=done_text, callback_data=GeoPresenceCb(action="acc_done"))
    done_row.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="back_to_geo"))
    done_row.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    done_row.adjust(1)
    kb.attach(done_row)

    text = (
        f"🌍 <b>Гео-сеть — фабрика присутствия</b>\n\n"
        f"<b>Шаг 6/8 — Аккаунты</b>\n"
        f"Выберите аккаунты для создания каналов.\n"
        f"Будет использован round-robin.\n\n"
        f"📍 Гео: {geo_label} ({n_cities} городов)\n"
        f"Выбрано аккаунтов: {sel_count}\n\n"
        f"Нажмите на аккаунт чтобы выбрать/снять:"
    )

    if send_new and original_message:
        await original_message.answer(
            text, reply_markup=kb.as_markup(), parse_mode="HTML"
        )
    elif hasattr(callback, "message") and callback.message:
        try:
            await callback.message.edit_text(
                text, reply_markup=kb.as_markup(), parse_mode="HTML"
            )
        except Exception as _e2:
            _e2s = str(_e2).lower()
            if ("message to edit not found" in _e2s or "message can't be edited" in _e2s) and hasattr(callback, "bot"):
                await callback.bot.send_message(
                    callback.from_user.id, text, reply_markup=kb.as_markup(), parse_mode="HTML"
                )
            else:
                log.warning("global_presence inline edit error: %s", _e2)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "acc_page"), GlobalPresenceFSM.choosing_accounts
)
async def cb_gp_acc_page(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    await _show_accounts_step(callback, state, pool, page=callback_data.page)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "acc_tog"), GlobalPresenceFSM.choosing_accounts
)
async def cb_gp_acc_toggle(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    acc_id = int(callback_data.item or 0)
    sd = await state.get_data()
    selected: list[int] = list(sd.get("selected_acc_ids") or [])
    if acc_id in selected:
        selected.remove(acc_id)
    else:
        selected.append(acc_id)
    await state.update_data(selected_acc_ids=selected)
    await _show_accounts_step(callback, state, pool)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "acc_all"), GlobalPresenceFSM.choosing_accounts
)
async def cb_gp_acc_all(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    try:
        all_accs = await pool.fetch(
            "SELECT id FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE",
            callback.from_user.id,
        )
    except Exception:
        log_exc_swallow(log, "cb_gp_acc_all: pool.fetch failed")
        all_accs = []
    await state.update_data(selected_acc_ids=[a["id"] for a in all_accs])
    await _show_accounts_step(callback, state, pool)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "acc_clear"), GlobalPresenceFSM.choosing_accounts
)
async def cb_gp_acc_clear(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    await state.update_data(selected_acc_ids=[])
    await _show_accounts_step(callback, state, pool)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "acc_done"), GlobalPresenceFSM.choosing_accounts
)
async def cb_gp_acc_done(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    sd = await state.get_data()
    selected_ids: list[int] = sd.get("selected_acc_ids") or []
    if not selected_ids:
        await callback.answer("⚠️ Выберите хотя бы один аккаунт!", show_alert=True)
        return
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.previewing)
    await _show_preview(callback, state, pool)


# ── Step 7: Preview ────────────────────────────────────────────────────────


def _ensure_plan_seed(sd: dict) -> int:
    """Зерно плана. Оно определяет ВСЁ содержимое (имена, описания, аватары),
    поэтому фиксируется один раз и переживает возвраты по мастеру — иначе
    каждое открытие предпросмотра показывало бы новый набор объектов."""
    seed = sd.get("plan_seed")
    if not seed:
        seed = random.randrange(1, 2**31)
    return int(seed)


async def _generate_targets(sd: dict, pool: asyncpg.Pool, owner_id: int) -> list[dict]:
    """Собрать цели плана генератором. Пустой список — гео ещё не выбрано.

    Занятые username подтягиваются из БД, чтобы аллокатор не выдал имя, уже
    стоящее на канале владельца: такую коллизию видно заранее, и падать из-за
    неё в бою незачем.
    """
    geo_list = enrich_geo_list(sd.get("geo_list") or [])
    if not geo_list:
        return []

    name_pattern = (sd.get("name_pattern") or "").strip()
    username_pattern = (sd.get("username_pattern") or "").strip()
    avatar_style = sd.get("avatar_style") or avatar_factory.DEFAULT_STYLE

    taken = await db.get_taken_usernames(pool, owner_id)

    return infra_generator.build_project_targets(
        geo_list,
        roles=_selected_roles(sd),
        levels=_selected_levels(sd),
        name_pool=[name_pattern] if name_pattern else None,
        username_pool=[username_pattern] if username_pattern else None,
        account_ids=sd.get("selected_acc_ids") or [],
        plan_seed=_ensure_plan_seed(sd),
        taken_usernames=taken,
        avatar_style=None if avatar_style == "none" else avatar_style,
        assign_usernames=not sd.get("no_username"),
    )


def _structure_line(sd: dict) -> str:
    roles = _selected_roles(sd)
    return ", ".join(
        infra_generator.ROLE_LIBRARY[r]["label"] for r in roles
    ) or "—"


def _levels_line(sd: dict) -> str:
    return ", ".join(
        infra_generator.LEVELS[lv]["label"] for lv in _selected_levels(sd)
    )


async def _show_preview(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    sd = await state.get_data()
    seed = _ensure_plan_seed(sd)
    if sd.get("plan_seed") != seed:
        await state.update_data(plan_seed=seed)
        sd["plan_seed"] = seed

    geo_preset = sd.get("geo_preset", "")
    selected_acc_ids: list[int] = sd.get("selected_acc_ids") or []
    template_name = sd.get("template_name") or "Нет"
    avatar_style = sd.get("avatar_style") or avatar_factory.DEFAULT_STYLE

    try:
        targets = await _generate_targets(sd, pool, callback.from_user.id)
    except Exception:
        log_exc_swallow(log, "_show_preview: сборка целей не удалась")
        targets = []

    if not targets:
        kb_empty = InlineKeyboardBuilder()
        kb_empty.button(text="✏️ Выбрать гео", callback_data=GeoPresenceCb(action="back_to_geo"))
        kb_empty.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
        kb_empty.adjust(1)
        await _edit(
            callback,
            "🌍 <b>Предпросмотр</b>\n\n"
            "⚠️ Не удалось собрать ни одного объекта.\n"
            "Обычно причина — не выбрана география или в списке нет городов.",
            markup=kb_empty.as_markup(),
        )
        return

    summary = infra_generator.summarize_targets(targets)

    # Аккаунты — для строки «кем создаём».
    acc_phones: list[str] = []
    if selected_acc_ids:
        try:
            acc_rows = await pool.fetch(
                "SELECT phone FROM tg_accounts WHERE id = ANY($1)", selected_acc_ids
            )
            acc_phones = [r["phone"] for r in acc_rows]
        except Exception:
            log_exc_swallow(log, "_show_preview: загрузка аккаунтов не удалась")

    geo_label = GEO_PRESETS.get(geo_preset, {}).get(
        "label", geo_preset or "Кастомный список"
    )
    estimated = estimate_duration_minutes(summary["total"])
    hours, mins = estimated // 60, estimated % 60
    duration_str = f"{hours}ч {mins}м" if hours else f"{mins}м"

    # Разбивка по типам активов — «что именно» создастся, а не общее число.
    asset_names = {"channel": "каналов", "group": "групп", "bot": "ботов"}
    breakdown = "\n".join(
        f"  • {asset_names.get(k, k)}: <b>{v}</b>"
        for k, v in sorted(summary["by_asset"].items(), key=lambda kv: -kv[1])
    )

    # Примеры — реальные цели плана, а не выдуманные образцы: те же имена
    # уйдут в исполнение, потому что генерация детерминирована по seed.
    sample_lines = []
    for t in targets[:4]:
        uname = f"@{t['planned_username']}" if t["planned_username"] else "(без юзернейма)"
        role_label = _presence_role_label(t["role"])
        sample_lines.append(
            f"  {role_label}\n"
            f"  ├ <b>{html.escape(t['planned_name'])}</b>\n"
            f"  ├ <code>{html.escape(uname)}</code>\n"
            f"  └ <i>{html.escape((t['planned_about'] or '—')[:70])}</i>"
        )
    sample_text = "\n\n".join(sample_lines)
    if summary["total"] > 4:
        sample_text += f"\n\n  <i>… и ещё {summary['total'] - 4} объектов</i>"

    accs_text = ", ".join(acc_phones[:4]) or "—"
    if len(acc_phones) > 4:
        accs_text += f" (+{len(acc_phones) - 4})"

    avatar_label = (
        "🚫 без аватаров"
        if avatar_style == "none"
        else avatar_factory.AVATAR_STYLES.get(avatar_style, {}).get("label", avatar_style)
    )

    # Честное предупреждение о целях без username: они станут приватными.
    uname_warn = ""
    if summary["missing_username"]:
        uname_warn = (
            f"\n⚠️ Без юзернейма останется {summary['missing_username']} объектов "
            f"(будут приватными)."
        )

    text = (
        f"🌍 <b>План проекта — предпросмотр</b>\n"
        f"{'─' * 28}\n"
        f"📍 Гео: {html.escape(geo_label)} — {summary['cities']} городов / "
        f"{summary['countries']} стран\n"
        f"🗺 Уровни: {_levels_line(sd)}\n"
        f"🏗 Структура: {html.escape(_structure_line(sd))}\n"
        f"📋 Шаблон оформления: {html.escape(template_name)}\n"
        f"🖼 Аватары: {avatar_label}\n"
        f"👤 Аккаунты: {html.escape(accs_text)} (round-robin)\n"
        f"⏱️ Длительность: ~{duration_str} (безопасный режим)\n"
        f"{'─' * 28}\n"
        f"<b>Будет создано: {summary['total']}</b>\n{breakdown}{uname_warn}\n"
        f"{'─' * 28}\n"
        f"<b>Примеры (реальные объекты плана):</b>\n\n{sample_text}"
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить", callback_data=GeoPresenceCb(action="confirm"))
    kb.adjust(1)

    edit_row = InlineKeyboardBuilder()
    edit_row.button(text="🏗 Структура", callback_data=GeoPresenceCb(action="edit_roles"))
    edit_row.button(text="🗺 Уровни", callback_data=GeoPresenceCb(action="edit_levels"))
    edit_row.button(text="🖼 Аватары", callback_data=GeoPresenceCb(action="edit_avatar"))
    edit_row.button(text="🎲 Другой набор", callback_data=GeoPresenceCb(action="reroll"))
    edit_row.adjust(2, 2)
    kb.attach(edit_row)

    nav_row = InlineKeyboardBuilder()
    nav_row.button(text="✏️ Гео", callback_data=GeoPresenceCb(action="back_to_geo"))
    nav_row.button(text="📋 Шаблон", callback_data=GeoPresenceCb(action="back_to_tpl"))
    nav_row.button(text="👤 Аккаунты", callback_data=GeoPresenceCb(action="back_to_acc"))
    nav_row.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    nav_row.adjust(3, 1)
    kb.attach(nav_row)

    await _edit(callback, text, markup=kb.as_markup())


@router.callback_query(
    GeoPresenceCb.filter(F.action == "reroll"), GlobalPresenceFSM.previewing
)
async def cb_gp_reroll(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    """Пересобрать план с новым зерном — «не нравятся названия, дай другие»."""
    await safe_answer(callback)
    await state.update_data(plan_seed=random.randrange(1, 2**31))
    await _show_preview(callback, state, pool)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "edit_roles"), GlobalPresenceFSM.previewing
)
async def cb_gp_edit_roles(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.choosing_structure)
    await _show_structure_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "edit_levels"), GlobalPresenceFSM.previewing
)
async def cb_gp_edit_levels(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.choosing_levels)
    await _show_levels_step(callback, state)


@router.callback_query(
    GeoPresenceCb.filter(F.action == "edit_avatar"), GlobalPresenceFSM.previewing
)
async def cb_gp_edit_avatar(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.choosing_avatar)
    await _show_avatar_step(callback, state)




@router.callback_query(
    GeoPresenceCb.filter(F.action == "confirm"), GlobalPresenceFSM.previewing
)
async def cb_gp_confirm_preview(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    try:
        await _cb_gp_confirm_preview_impl(callback, state, pool)
    except Exception as exc:
        log.exception("cb_gp_confirm_preview failed: %s", exc)
        try:
            await callback.message.answer(
                "⚠️ Внутренняя ошибка. Попробуйте ещё раз или нажмите ❌ Отмена.",
                reply_markup=terminal_kb(),
            )
        except Exception as e:
            log.warning("handler error in cb_gp_confirm_preview: %s", e)


async def _cb_gp_confirm_preview_impl(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    sd = await state.get_data()
    geo_list: list[dict] = enrich_geo_list(sd.get("geo_list") or [])
    selected_acc_ids: list[int] = sd.get("selected_acc_ids") or []
    template_name = sd.get("template_name") or "Нет"
    geo_preset = sd.get("geo_preset", "")

    n_cities = len(geo_list)
    n_accs = len(selected_acc_ids)
    geo_label = GEO_PRESETS.get(geo_preset, {}).get(
        "label", geo_preset or "Кастомный список"
    )

    # Число объектов считается по РЕАЛЬНЫМ целям: города × тематики × уровни.
    # Раньше здесь стояло число городов — на структуре из 4 тематик экран
    # обещал вчетверо меньше объектов, чем создавалось.
    try:
        targets = await _generate_targets(sd, pool, callback.from_user.id)
    except Exception:
        log_exc_swallow(log, "_cb_gp_confirm_preview_impl: сборка целей не удалась")
        targets = []
    if not targets:
        await _edit(
            callback,
            "❌ <b>Не удалось собрать объекты плана</b>\n\n"
            "Проверьте географию и структуру.",
        )
        return

    summary = infra_generator.summarize_targets(targets)
    n_targets = summary["total"]
    asset_names = {"channel": "каналов", "group": "групп", "bot": "ботов"}
    breakdown = ", ".join(
        f"{v} {asset_names.get(k, k)}" for k, v in sorted(summary["by_asset"].items())
    )

    estimated = estimate_duration_minutes(n_targets)
    hours = estimated // 60
    mins = estimated % 60
    duration_str = f"~{hours}ч {mins}м" if hours else f"~{mins}м"

    warning = ""
    if n_targets > 20:
        warning = (
            f"\n\n⚠️ <b>Внимание:</b> будет создано {n_targets} объектов. "
            f"Это займёт значительное время. Убедитесь, что аккаунтов достаточно ({n_accs})."
        )

    # Intelligence block — fetch and decision check are separated so that
    # a failure in go_decision UI (e.g. edit_text raises) cannot swallow the block.
    intel = None
    intel_text = ""
    try:
        intel = await asyncio.wait_for(
            intelligence_engine.get_pre_launch_intelligence(
                pool,
                callback.from_user.id,
                "global_presence",
                n_targets,
                account_ids=selected_acc_ids if selected_acc_ids else None,
            ),
            timeout=30.0,
        )
        intel_text = intelligence_engine.format_pre_launch_block(intel)
    except (asyncio.TimeoutError, Exception):
        intel_text = ""

    if intel is not None and not intel.go_decision:
        await state.set_state(GlobalPresenceFSM.previewing)
        kb_err = InlineKeyboardBuilder()
        kb_err.button(
            text="◀️ Назад к предпросмотру",
            callback_data=GeoPresenceCb(action="back_to_preview"),
        )
        kb_err.button(
            text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel")
        )
        kb_err.adjust(1)
        await _edit(
            callback,
            f"🚫 <b>Запуск заблокирован</b>\n\n"
            f"{html.escape(intel.go_reason)}\n\n"
            f"Исправьте проблему и попробуйте снова.",
            markup=kb_err.as_markup(),
        )
        return

    await state.set_state(GlobalPresenceFSM.confirming)

    kb = InlineKeyboardBuilder()
    kb.button(text="🚀 Запустить", callback_data=GeoPresenceCb(action="launch"))
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="back_to_preview"))
    kb.button(text="❌ Отмена", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(1)

    if intel_text and len(intel_text) > 600:
        intel_text = intel_text[:597] + "…"
    intel_section = f"\n\n{intel_text}" if intel_text else ""

    # Escape user-provided strings to prevent HTML parse errors
    safe_geo_label = html.escape(geo_label)
    safe_template = html.escape(template_name)
    safe_structure = html.escape(_structure_line(sd))
    pattern_line = (sd.get("name_pattern") or "").strip()
    pattern_display = (
        f"<code>{html.escape(pattern_line)}</code>"
        if pattern_line
        else "библиотека тематик (разные названия)"
    )

    await callback.message.edit_text(
        f"🌍 <b>Финальное подтверждение</b>\n"
        f"{'─' * 28}\n\n"
        f"<b>Что будет создано:</b>\n"
        f"🏗 Структура: {safe_structure}\n"
        f"🗺 Уровни: {_levels_line(sd)}\n"
        f"📍 Гео: {safe_geo_label} ({n_cities} городов)\n"
        f"🔤 Названия: {pattern_display}\n"
        f"📋 Шаблон: {safe_template}\n"
        f"👤 Аккаунтов: {n_accs} (round-robin)\n"
        f"⏱️ ETA: {duration_str} (безопасный режим)\n\n"
        f"🔢 Итого: <b>{n_targets} объектов</b> — {breakdown}.\n"
        f"Операция запустится через очередь — вы получите уведомление о завершении."
        f"{warning}"
        f"{intel_section}\n\n"
        f"<b>Запустить?</b>",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


# ── Step 8: Launch ─────────────────────────────────────────────────────────


async def _submit_plan(
    pool: asyncpg.Pool,
    owner_id: int,
    sd: dict,
    targets: list[dict],
    op_type: str,
    plan_asset_type: str,
) -> tuple[int | None, int | None]:
    """Создать план, записать цели, поставить операцию. → (plan_id, op_id).

    op_id = None означает: план в БД есть, но в очередь он не встал. Вызывающий
    обязан это показать — «тихий успех» здесь стоил бы пользователю ожидания
    операции, которой не существует.
    """
    # Личность нажатия — СОДЕРЖИМОЕ плана, а не его свежий id: второй план с
    # тем же содержимым заставил бы флот создать те же каналы, группы и ботов
    # по второму разу (защита исполнителя привязана к целям ОДНОГО плана).
    plan_id, _plan_reused = await db.find_or_create_global_presence_plan(
        pool,
        owner_id=owner_id,
        asset_type=plan_asset_type,
        # name_pattern — NOT NULL в схеме; при работе от библиотеки конкретного
        # паттерна нет, поэтому пишем честную пометку, а не пустую строку.
        name_pattern=(sd.get("name_pattern") or "").strip() or "[библиотека тематик]",
        username_pattern=(sd.get("username_pattern") or "").strip() or None,
        geo_selection={
            "preset": sd.get("geo_preset", ""),
            "count": len(sd.get("geo_list") or []),
        },
        account_selection={"account_ids": sd.get("selected_acc_ids") or []},
        template_id=sd.get("template_id"),
        roles=_selected_roles(sd),
        levels=_selected_levels(sd),
        name_pool=[sd["name_pattern"]] if (sd.get("name_pattern") or "").strip() else None,
        username_pool=[sd["username_pattern"]]
        if (sd.get("username_pattern") or "").strip()
        else None,
        avatar_style=(sd.get("avatar_style") or avatar_factory.DEFAULT_STYLE),
        plan_seed=sd.get("plan_seed"),
        targets=targets,
    )
    if _plan_reused:
        # За переиспользованным планом операция, скорее всего, уже стоит —
        # тогда возвращаем её, чтобы владелец не увидел в очереди две. Если
        # первое нажатие до постановки не дошло, ставим её ниже: план без
        # операции навсегда остаётся «Ожидает 0/N».
        _existing_op = await pool.fetchval(
            "SELECT op_id FROM global_presence_plans WHERE id=$1", plan_id)
        if _existing_op:
            log.info(
                "global_presence: повтор нажатия — план %s и операция %s уже "
                "созданы, второй раз флот не гоняем", plan_id, int(_existing_op))
            return plan_id, int(_existing_op)

    try:
        op_id = await operation_bus.submit(
            pool, owner_id, op_type, {"plan_id": plan_id}, total_items=len(targets)
        )
    except Exception as exc:
        log.error("global_presence: постановка операции %s не удалась: %s", op_type, exc)
        # План уже в БД со статусом 'queued', но операции за ним нет. Без пометки
        # он навсегда остаётся «Ожидает 0/N»: UI показывает «в очереди», а старта
        # не будет никогда — и, главное, кнопка «Повтор» его НЕ оживит, потому что
        # reset_failed_targets сбрасывает только цели со статусом 'failed', а тут
        # все цели остались 'pending' (операция их не трогала) → «нет повторяемых
        # ошибок». Это и есть «гео-сеть не начинает создавать»: зомби-план.
        # Переводим и план, и его цели в 'failed' с причиной — статус становится
        # честным («❌ ошибка» + причина в меню), а повтор начинает работать.
        try:
            reason = (str(exc)[:180] or "операция не поставлена в очередь").strip()
            await pool.execute(
                "UPDATE global_presence_plans SET status='failed', updated_at=now() "
                "WHERE id=$1 AND owner_id=$2 AND status IN ('queued', 'draft')",
                plan_id, owner_id,
            )
            await pool.execute(
                "UPDATE global_presence_targets SET status='failed', retryable=TRUE, "
                "error_message=$2 WHERE plan_id=$1 AND status='pending'",
                plan_id, f"Операция не поставлена в очередь: {reason}",
            )
        except Exception:
            log_exc_swallow(
                log, f"global_presence: пометка незапущенного плана {plan_id} не удалась")
        return plan_id, None

    if op_id:
        await db.link_plan_to_operation(pool, plan_id, op_id)
    return plan_id, op_id


@router.callback_query(
    GeoPresenceCb.filter(F.action == "launch"), GlobalPresenceFSM.confirming
)
async def cb_gp_launch(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    # Проверка давления инфраструктуры
    ready, reason = await infra_orchestrator.is_ready_for_op(
        pool, callback.from_user.id
    )
    if not ready:
        await callback.answer(f"🚫 {reason}", show_alert=True)
        return
    warn = await infra_orchestrator.get_pressure_warning(pool, callback.from_user.id)
    await callback.answer(warn or "⏳ Создаём план…", show_alert=bool(warn))

    sd = await state.get_data()
    owner_id = callback.from_user.id
    asset_type = sd.get("asset_type", "channel")

    if not (sd.get("geo_list") and sd.get("selected_acc_ids")):
        log.warning(
            "global_presence launch rejected: missing data user_id=%s geo=%d accounts=%d",
            owner_id,
            len(sd.get("geo_list") or []),
            len(sd.get("selected_acc_ids") or []),
        )
        await _edit(callback, "❌ Недостаточно данных для запуска. Начните сначала.")
        await state.clear()
        return

    try:
        targets = await _generate_targets(sd, pool, owner_id)
    except Exception:
        log_exc_swallow(log, "cb_gp_launch: сборка целей не удалась")
        targets = []

    if not targets:
        await _edit(
            callback,
            "❌ <b>Не удалось собрать объекты плана</b>\n\n"
            "Проверьте географию и структуру и попробуйте снова.",
        )
        return

    from services.geo_va_link import MAX_GEO_TARGETS
    if len(targets) > MAX_GEO_TARGETS:
        await _edit(
            callback,
            f"❌ В одном плане не более {MAX_GEO_TARGETS} ресурсов. "
            "Уменьшите число городов или элементов структуры.",
        )
        return

    # Боты создаются через BotFather отдельным исполнителем, каналы и группы —
    # общим. Поэтому план делится по этой границе, а не по каждому типу актива:
    # каналы и чаты одной структуры остаются в одной операции.
    bot_targets = [t for t in targets if t.get("asset_type") == "bot"]
    main_targets = [t for t in targets if t.get("asset_type") != "bot"]

    launched: list[tuple[str, int, int | None]] = []  # (подпись, plan_id, op_id)
    primary_plan_id: int | None = None

    if main_targets:
        plan_id, op_id = await _submit_plan(
            pool,
            owner_id,
            sd,
            main_targets,
            "global_presence_channel",
            "channel",
        )
        primary_plan_id = plan_id
        launched.append(("📡 Каналы и группы", plan_id, op_id))

    if bot_targets:
        plan_id_b, op_id_b = await _submit_plan(
            pool, owner_id, sd, bot_targets, "global_presence_bot", "bot"
        )
        if primary_plan_id is None:
            primary_plan_id = plan_id_b
        launched.append(("🤖 Боты", plan_id_b, op_id_b))

    if not launched or primary_plan_id is None:
        await _edit(
            callback,
            "❌ <b>Не удалось создать план</b>\n\nПовторите попытку.",
        )
        return

    log.info(
        "global_presence launch: user=%s asset_type=%s targets=%d (bots=%d) plans=%s",
        owner_id,
        asset_type,
        len(targets),
        len(bot_targets),
        [(p, o) for _, p, o in launched],
    )

    # Экосистема под проект — чтобы созданные активы сразу были сгруппированы,
    # а не растворились в общем списке каналов.
    try:
        from services import ecosystem_brain as _eb

        # Повтор нажатия садится на ТОТ ЖЕ план (дверь по содержимому в
        # find_or_create_global_presence_plan), и экосистему ему заводить
        # второй раз не нужно: владелец увидел бы в списке две одинаковые
        # структуры, а событие «план запущен» записалось бы дважды. Признак
        # того, что первая попытка уже всё сделала, — ecosystem_id на плане.
        _eco_id = await pool.fetchval(
            "SELECT ecosystem_id FROM global_presence_plans WHERE id=$1",
            primary_plan_id,
        )
        if not _eco_id:
            _geo_label = (
                GEO_PRESETS.get(sd.get("geo_preset", ""), {}).get("label")
                or f"{len(sd.get('geo_list') or [])} городов"
            )
            _eco_id = await _eb.create_ecosystem(
                pool,
                owner_id,
                f"GP: {_structure_line(sd)} — {_geo_label}"[:120],
                ecosystem_type="global_presence",
                region=sd.get("geo_preset") or None,
            )
            for _, _pid, _ in launched:
                await pool.execute(
                    "UPDATE global_presence_plans SET ecosystem_id=$1 WHERE id=$2",
                    _eco_id,
                    _pid,
                )
            await _eb.record_event(
                pool,
                _eco_id,
                owner_id,
                "plan_started",
                f"GP план #{primary_plan_id} запущен ({len(targets)} объектов)",
                severity="info",
                details={"plan_id": primary_plan_id, "asset_type": asset_type},
            )
    except Exception as _eco_err:
        log.debug("global_presence: авто-создание экосистемы не удалось: %s", _eco_err)

    await state.clear()

    summary = infra_generator.summarize_targets(targets)
    asset_names = {"channel": "каналов", "group": "групп", "bot": "ботов"}
    breakdown = "\n".join(
        f"  • {asset_names.get(k, k)}: <b>{v}</b>" for k, v in sorted(summary["by_asset"].items())
    )
    queue_lines = []
    for label, plan_id_x, op_id_x in launched:
        if op_id_x:
            queue_lines.append(f"{label}: план #{plan_id_x}, операция #{op_id_x}")
        else:
            # Честно: план сохранён, но в очередь не встал — иначе пользователь
            # будет ждать выполнения, которого не начнётся.
            queue_lines.append(
                f"{label}: план #{plan_id_x} — ⚠️ <b>не встал в очередь</b>, "
                f"запустите повтор из «Мои планы»"
            )
    queue_text = "\n".join(queue_lines)

    kb = InlineKeyboardBuilder()
    kb.button(
        text="📊 Прогресс",
        callback_data=GeoPresenceCb(action="progress", plan_id=primary_plan_id),
    )
    kb.button(text="📋 Мои планы", callback_data=GeoPresenceCb(action="plans_list"))
    kb.button(text="◀️ Назад к меню", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(1)

    await _edit(
        callback,
        f"✅ <b>Проект запущен</b>\n"
        f"{'─' * 28}\n"
        f"Всего объектов: <b>{summary['total']}</b>\n{breakdown}\n\n"
        f"{queue_text}\n\n"
        f"Вы получите уведомление по завершении.\n"
        f"Нажмите «Прогресс» для отслеживания.",
        markup=kb.as_markup(),
    )



# ── Progress & Report ──────────────────────────────────────────────────────


@router.callback_query(GeoPresenceCb.filter(F.action == "launch"))
async def cb_gp_launch_stale(callback: CallbackQuery, state: FSMContext) -> None:
    current_state = await state.get_state()
    log.warning(
        "global_presence stale launch callback: user_id=%s state=%s data=%s",
        callback.from_user.id,
        current_state,
        callback.data,
    )
    await state.clear()
    kb = InlineKeyboardBuilder()
    kb.button(
        text="🌍 Открыть гео-сеть", callback_data=GeoPresenceCb(action="menu")
    )
    kb.adjust(1)
    await callback.answer(
        "Сессия мастера устарела. Начните запуск заново.", show_alert=True
    )
    await callback.message.edit_text(
        "⚠️ <b>Запуск не принят</b>\n\n"
        "Сессия мастера устарела или бот перезапускался между шагами. "
        "Откройте гео-сеть и соберите план ещё раз.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(GeoPresenceCb.filter(F.action == "progress"))
async def cb_gp_progress(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    pool: asyncpg.Pool,
) -> None:
    plan_id = callback_data.plan_id
    if not plan_id:
        await callback.answer("Укажите ID плана", show_alert=True)
        return

    try:
        plan = await db.get_global_presence_plan(pool, plan_id, callback.from_user.id)
    except Exception:
        log_exc_swallow(log, "cb_gp_progress: get_global_presence_plan failed")
        await callback.answer("⚠️ Не удалось загрузить план. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    if not plan:
        await callback.answer("План не найден", show_alert=True)
        return
    await safe_answer(callback)

    try:
        stats = await db.get_global_presence_stats(
            pool, plan_id, owner_id=callback.from_user.id
        )
        op_id = plan.get("op_id")
        op_status = "—"
        if op_id:
            op_row = await pool.fetchrow(
                "SELECT status, done_items, total_items FROM operation_queue WHERE id=$1",
                op_id,
            )
            if op_row:
                op_status = op_row["status"]
        current_row = await pool.fetchrow(
            "SELECT city FROM global_presence_targets WHERE plan_id=$1 AND status='running' LIMIT 1",
            plan_id,
        )
        current_city = current_row["city"] if current_row else "—"
    except Exception:
        log_exc_swallow(log, "cb_gp_progress: stats/operation fetch failed")
        stats = {"total": 0, "done": 0, "failed": 0, "pending": 0}
        op_id = None
        op_status = "—"
        current_city = "—"

    total = stats["total"]
    done = stats["done"]
    failed = stats["failed"]
    pending = stats["pending"]
    running_now = stats.get("running", 0)

    # Percent: done out of total (includes running-in-progress items in denominator)
    pct = int(done / total * 100) if total else 0
    bar_filled = pct // 10
    bar = "█" * bar_filled + "░" * (10 - bar_filled)

    # Estimate remaining: pending + currently running (they haven't completed yet)
    remaining = pending + running_now
    estimated_remaining = estimate_duration_minutes(remaining)
    hours = estimated_remaining // 60
    mins = estimated_remaining % 60
    remaining_str = f"~{hours}ч {mins}м" if hours else f"~{mins}м"

    status_map = {
        "queued": "В очереди",
        "running": "Выполняется",
        "done": "Завершён",
        "failed": "Ошибка",
        "cancelled": "Отменён",
        "draft": "Черновик",
    }

    running_line = f"🔄 Выполняется: {running_now}\n" if running_now > 0 else ""
    text = (
        f"🌍 <b>Гео-сеть — план #{plan_id}</b>\n"
        f"Статус: {status_map.get(plan['status'], plan['status'])}\n"
        f"{'─' * 28}\n"
        f"Всего: {total}\n"
        f"✅ Создано: {done}\n"
        f"❌ Ошибок: {failed}\n"
        f"⏳ Ожидают: {pending}\n"
        f"{running_line}"
        f"⚡ Текущий: {current_city}\n\n"
        f"Прогресс: {bar} {pct}%\n"
        f"Осталось: {remaining_str}\n"
        f"Операция: #{op_id or '—'} ({op_status})"
    )

    # Auto-sync plan status if operation finished but plan stuck
    synced_status = None
    if plan["status"] in ("running", "queued") and op_status in (
        "done",
        "failed",
        "cancelled",
    ):
        try:
            synced_status = await db.sync_plan_status_from_op(pool, plan_id)
            if synced_status:
                plan = await db.get_global_presence_plan(
                    pool, plan_id, callback.from_user.id
                )
        except Exception:
            log_exc_swallow(
                log,
                f"global_presence: sync_plan_status_from_op failed plan_id={plan_id}",
            )

    kb = InlineKeyboardBuilder()
    kb.button(
        text="🔄 Обновить",
        callback_data=GeoPresenceCb(action="progress", plan_id=plan_id),
    )
    if plan["status"] in ("running", "queued"):
        kb.button(
            text="🚫 Отменить план",
            callback_data=GeoPresenceCb(action="cancel_plan", plan_id=plan_id),
        )
    if failed > 0:
        kb.button(
            text="🔁 Повторить ошибки",
            callback_data=GeoPresenceCb(action="retry", plan_id=plan_id),
        )
    kb.button(
        text="📋 Отчёт", callback_data=GeoPresenceCb(action="report", plan_id=plan_id)
    )
    kb.button(text="◀️ Мои планы", callback_data=GeoPresenceCb(action="plans_list"))
    kb.adjust(2)

    if synced_status:
        sync_note = {
            "done": "✅ завершён",
            "failed": "❌ ошибка",
            "cancelled": "🚫 отменён",
        }.get(synced_status, synced_status)
        text += f"\n\n<i>Статус синхронизирован: операция {sync_note}</i>"

    await _edit(callback, text, markup=kb.as_markup())


@router.callback_query(GeoPresenceCb.filter(F.action == "retry"))
async def cb_gp_retry(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    pool: asyncpg.Pool,
) -> None:
    if not await require_plan(pool, callback.from_user.id, "enterprise"):
        await safe_answer(callback)

        await callback.message.edit_text(
            locked_text("Гео-сеть", "enterprise"),
            parse_mode="HTML",
            reply_markup=subscription_locked_markup("enterprise", back_callback=BmCb(action="visibility")),
        )
        return
    plan_id = callback_data.plan_id
    try:
        plan = await db.get_global_presence_plan(pool, plan_id, callback.from_user.id)
    except Exception:
        log_exc_swallow(log, "cb_gp_retry: get_global_presence_plan failed")
        await callback.answer("⚠️ Не удалось загрузить план. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    if not plan:
        await callback.answer("План не найден", show_alert=True)
        return

    try:
        reset_count = await db.reset_failed_targets(
            pool, plan_id, owner_id=callback.from_user.id
        )
    except Exception:
        log_exc_swallow(log, "cb_gp_retry: reset_failed_targets failed")
        await callback.answer("⚠️ Не удалось вернуть цели в работу. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    if reset_count == 0:
        await callback.answer("Нет повторяемых ошибок", show_alert=True)
        return

    # Determine correct op_type from plan's asset_type
    _asset = plan["asset_type"] if plan else "channel"
    if _asset == "bot":
        _retry_op_type = "global_presence_bot"
    elif _asset == "package":
        _retry_op_type = "global_presence_package"
    elif _asset == "full_package":
        _retry_op_type = "global_presence_full_package"
    else:
        _retry_op_type = "global_presence_channel"

    try:
        op_id = await operation_bus.submit(
            pool,
            callback.from_user.id,
            _retry_op_type,
            {"plan_id": plan_id},
            total_items=reset_count,
        )
        await db.link_plan_to_operation(pool, plan_id, op_id)
        log.info(
            "cb_gp_retry: plan=%d reset=%d op=%d user=%s",
            plan_id,
            reset_count,
            op_id,
            callback.from_user.id,
        )
    except Exception:
        log_exc_swallow(log, "cb_gp_retry: operation_queue insert failed")
        await callback.answer("⚠️ Не удалось поставить в очередь. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    await callback.answer(
        f"✅ {reset_count} целей поставлено в очередь на повтор (op #{op_id})",
        show_alert=True,
    )


@router.callback_query(GeoPresenceCb.filter(F.action == "report"))
async def cb_gp_report(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    pool: asyncpg.Pool,
) -> None:
    plan_id = callback_data.plan_id
    try:
        plan = await db.get_global_presence_plan(pool, plan_id, callback.from_user.id)
    except Exception:
        log_exc_swallow(log, "cb_gp_report: get_global_presence_plan failed")
        await callback.answer("⚠️ Не удалось загрузить план. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    if not plan:
        await callback.answer("План не найден", show_alert=True)
        return
    await safe_answer(callback)
    adopted_plan = _all_targets_adopted(plan)

    try:
        stats = await db.get_global_presence_stats(
            pool, plan_id, owner_id=callback.from_user.id
        )
        # Разбивка по ролям и типам — «что именно получилось», а не одно число.
        by_role = await pool.fetch(
            "SELECT COALESCE(role,'—') AS role, asset_type, "
            "       COUNT(*) FILTER (WHERE status='done')   AS done, "
            "       COUNT(*) FILTER (WHERE status='failed') AS failed, "
            "       COUNT(*) FILTER (WHERE avatar_applied)  AS with_avatar, "
            "       COUNT(*) FILTER (WHERE final_username IS NOT NULL) AS with_uname "
            "  FROM global_presence_targets WHERE plan_id=$1 "
            " GROUP BY 1,2 ORDER BY 1",
            plan_id,
        )
        done_targets = await pool.fetch(
            "SELECT city, planned_name, final_username, planned_username, "
            "       result_asset_id, avatar_applied, role "
            "  FROM global_presence_targets WHERE plan_id=$1 AND status='done' "
            " ORDER BY id LIMIT 10",
            plan_id,
        )
        failed_targets = await pool.fetch(
            "SELECT city, planned_name, error_message "
            "FROM global_presence_targets WHERE plan_id=$1 AND status='failed' LIMIT 10",
            plan_id,
        )
    except Exception:
        log_exc_swallow(log, "cb_gp_report: stats/targets fetch failed")
        stats = {"total": 0, "done": 0, "failed": 0, "pending": 0}
        by_role, done_targets, failed_targets = [], [], []

    role_lines = []
    total_avatars = total_unames = adopted = 0
    for r in by_role:
        label = _presence_role_label(r["role"])
        kind = {"channel": "канал", "group": "группа", "bot": "бот"}.get(
            r["asset_type"], r["asset_type"]
        )
        is_existing = adopted_plan or r["role"] == EXISTING_ROLE
        if is_existing:
            label = _presence_role_label(EXISTING_ROLE)
            adopted += r["done"] or 0
        else:
            total_avatars += r["with_avatar"] or 0
            total_unames += r["with_uname"] or 0
        fail_part = f", ошибок {r['failed']}" if r["failed"] else ""
        role_lines.append(
            f"  • {html.escape(str(label))} ({kind}): "
            f"{'добавлено' if is_existing else 'создано'} {r['done']}{fail_part}"
        )
    role_text = "\n".join(role_lines)

    done_lines = "\n".join(
        f"  ✅ {html.escape(t['city'] or '?')}: {html.escape(t['planned_name'] or '?')}"
        # Показываем ФАКТИЧЕСКИЙ username: запланированный мог быть занят.
        + (f" → @{html.escape(t['final_username'])}" if t["final_username"] else " <i>(без юзернейма)</i>")
        + (" · добавлен" if adopted_plan or t["role"] == EXISTING_ROLE else
           "" if t["avatar_applied"] else " ⚠️ без аватара")
        for t in done_targets
    )
    if stats["done"] > len(done_targets):
        done_lines += f"\n  … и ещё {stats['done'] - len(done_targets)}"

    fail_lines = "\n".join(
        f"  ❌ {html.escape(t['city'] or '?')}: {html.escape((t['error_message'] or '?')[:60])}"
        for t in failed_targets[:5]
    )

    _status_ru = {
        "queued": "В очереди",
        "running": "Выполняется",
        "done": "Завершён",
        "failed": "Ошибка",
        "cancelled": "Отменён",
        "draft": "Черновик",
    }
    # Честная сводка оформления: «создано» и «оформлено» — разные числа, и
    # объект без аватара/username хуже ранжируется, поэтому это видно в отчёте.
    dressing = ""
    created = stats["done"] - adopted
    if created:
        dressing = (
            f"🖼 С аватаром: {total_avatars} из {created}\n"
            f"🔗 С юзернеймом: {total_unames} из {created}\n"
        )
    adopted_line = f"🔗 Добавлено из своих каналов: {adopted}\n" if adopted else ""

    text = (
        f"📊 <b>Отчёт по проекту #{plan_id}</b>\n"
        f"{'─' * 28}\n"
        f"Статус: {_status_ru.get(plan['status'], plan['status'])}\n\n"
        f"📊 Всего объектов: {stats['total']}\n"
        f"✅ Создано: {created}\n"
        f"{adopted_line}"
        f"❌ Ошибок: {stats['failed']}\n"
        f"⏳ Ожидают: {stats['pending']}\n"
        f"{dressing}"
        + (f"\n<b>По тематикам:</b>\n{role_text}\n" if role_text else "")
        + (f"\n<b>Готовые объекты:</b>\n{done_lines}\n" if done_lines else "")
        + (f"\n<b>Ошибки:</b>\n{fail_lines}" if fail_lines else "")
    )

    kb = InlineKeyboardBuilder()
    if stats["done"]:
        kb.button(
            text="📥 Экспорт ссылок",
            callback_data=GeoPresenceCb(action="export", plan_id=plan_id),
        )
        kb.button(
            text="🗂 Каталог",
            callback_data=GeoPresenceCb(action="catalog", plan_id=plan_id),
        )
        kb.button(
            text="🧰 Пакетные операции",
            callback_data=GeoPresenceCb(action="bulk_menu", plan_id=plan_id),
        )
    kb.button(
        text="◀️ Прогресс",
        callback_data=GeoPresenceCb(action="progress", plan_id=plan_id),
    )
    kb.adjust(2, 1, 1)
    await _edit(callback, text, markup=kb.as_markup())


# ── Каталог: экспорт ссылок ────────────────────────────────────────────────


@router.callback_query(GeoPresenceCb.filter(F.action == "export"))
async def cb_gp_export(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    pool: asyncpg.Pool,
) -> None:
    """Выгрузка каталога объектов проекта в CSV.

    Ссылки на созданное — главный практический результат проекта; без выгрузки
    их пришлось бы переписывать с экрана вручную.
    """
    plan_id = callback_data.plan_id
    plan = await db.get_global_presence_plan(pool, plan_id, callback.from_user.id)
    if not plan:
        await callback.answer("План не найден", show_alert=True)
        return
    await safe_answer(callback)
    adopted_plan = _all_targets_adopted(plan)

    try:
        rows = await pool.fetch(
            "SELECT t.country, t.region, t.city, t.role, t.level, t.asset_type, "
            "       t.planned_name, COALESCE(t.final_username, t.planned_username) AS uname, "
            "       t.result_asset_id, t.avatar_applied, t.status, t.error_message, "
            "       a.phone "
            "  FROM global_presence_targets t "
            "  LEFT JOIN tg_accounts a ON a.id = t.selected_account_id "
            " WHERE t.plan_id=$1 ORDER BY t.id",
            plan_id,
        )
    except Exception:
        log_exc_swallow(log, "cb_gp_export: выборка целей не удалась")
        await callback.answer("⚠️ Не удалось выгрузить цели. Попробуйте ещё раз через минуту.", show_alert=True)
        return

    if not rows:
        await callback.answer("В плане нет объектов", show_alert=True)
        return

    import csv
    import io as _io

    buf = _io.StringIO()
    writer = safe_csv_writer(buf, delimiter=";")
    writer.writerow(
        ["Страна", "Регион", "Город", "Тематика", "Уровень", "Тип", "Название",
         "Username", "Ссылка", "ID", "Аватар", "Статус", "Аккаунт", "Ошибка"]
    )
    for r in rows:
        uname = r["uname"] or ""
        is_existing = adopted_plan or r["role"] == EXISTING_ROLE
        writer.writerow(
            [
                r["country"] or "", r["region"] or "", r["city"] or "",
                _presence_role_label(EXISTING_ROLE if is_existing else r["role"]),
                r["level"] or "", r["asset_type"] or "",
                r["planned_name"] or "",
                f"@{uname}" if uname else "",
                f"https://t.me/{uname}" if uname else "",
                r["result_asset_id"] or "",
                "без изменений" if is_existing else "да" if r["avatar_applied"] else "нет",
                "добавлен" if is_existing else r["status"] or "",
                r["phone"] or "",
                (r["error_message"] or "")[:200],
            ]
        )

    from aiogram.types import BufferedInputFile

    # BOM — чтобы Excel не открыл кириллицу кракозябрами.
    data = ("﻿" + buf.getvalue()).encode("utf-8")
    n_links = sum(1 for r in rows if r["uname"] and r["status"] == "done")
    try:
        await callback.message.answer_document(
            BufferedInputFile(data, filename=f"project_{plan_id}.csv"),
            caption=(
                f"📥 <b>Каталог проекта #{plan_id}</b>\n"
                f"Объектов: {len(rows)}, публичных ссылок: {n_links}"
            ),
            parse_mode="HTML",
        )
    except Exception as exc:
        log.warning("cb_gp_export: отправка файла не удалась: %s", exc)
        await callback.answer("Не удалось отправить файл", show_alert=True)


# ── Каталог объектов: фильтры и просмотр ───────────────────────────────────
#
# Экспорт CSV отвечает на «отдай мне всё», каталог — на «покажи конкретное»:
# какие объекты в Краснодарском крае упали, где не встал username, что вышло по
# тематике «Работа». Без фильтров на 1500 объектах отчёт нечитаем.

_CAT_PAGE_SIZE = 8
_CAT_ANY = "-"  # значение фильтра «любой»

_CAT_STATUS_LABELS = {
    "done": "✅ созданные",
    "failed": "❌ ошибки",
    "pending": "⏳ ожидают",
    "running": "🔄 в работе",
}


def _parse_catalog_filter(item: str | None) -> tuple[str, str, str]:
    """item = 'role|asset|status'. Пропуски и мусор → «любой».

    Фильтр едет в callback_data (64 байта), поэтому кодируется строкой, а не
    хранится в FSM: каталог должен открываться из отчёта и после перезапуска
    бота, где состояния мастера уже нет.
    """
    parts = (item or "").split("|")
    parts += [_CAT_ANY] * (3 - len(parts))
    role, asset, status = (p.strip() or _CAT_ANY for p in parts[:3])
    if role != _CAT_ANY and role not in infra_generator.ROLE_LIBRARY:
        role = _CAT_ANY
    if asset not in (_CAT_ANY, "channel", "group", "bot"):
        asset = _CAT_ANY
    if status not in (_CAT_ANY, *_CAT_STATUS_LABELS):
        status = _CAT_ANY
    return role, asset, status


def _catalog_item(role: str, asset: str, status: str) -> str:
    return f"{role}|{asset}|{status}"


@router.callback_query(GeoPresenceCb.filter(F.action == "catalog"))
async def cb_gp_catalog(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    pool: asyncpg.Pool,
) -> None:
    plan_id = callback_data.plan_id
    plan = await db.get_global_presence_plan(pool, plan_id, callback.from_user.id)
    if not plan:
        await callback.answer("План не найден", show_alert=True)
        return
    await safe_answer(callback)
    adopted_plan = _all_targets_adopted(plan)

    role, asset, status = _parse_catalog_filter(callback_data.item)
    page = max(0, callback_data.page)

    where = ["plan_id = $1"]
    args: list = [plan_id]
    if role != _CAT_ANY:
        args.append(role)
        where.append(f"role = ${len(args)}")
    if asset != _CAT_ANY:
        args.append(asset)
        where.append(f"asset_type = ${len(args)}")
    if status != _CAT_ANY:
        args.append(status)
        where.append(f"status = ${len(args)}")
    where_sql = " AND ".join(where)

    try:
        total = await pool.fetchval(
            f"SELECT COUNT(*) FROM global_presence_targets WHERE {where_sql}", *args
        )
        rows = await pool.fetch(
            f"SELECT city, region, planned_name, final_username, planned_username, "
            f"       status, role, asset_type, avatar_applied, error_message "
            f"  FROM global_presence_targets WHERE {where_sql} "
            f" ORDER BY id LIMIT {_CAT_PAGE_SIZE + 1} OFFSET {page * _CAT_PAGE_SIZE}",
            *args,
        )
        # Тематики и типы, которые в плане ЕСТЬ: показывать фильтр по роли,
        # которой в проекте нет, — обещать пустой экран.
        present = await pool.fetch(
            "SELECT DISTINCT role, asset_type FROM global_presence_targets WHERE plan_id=$1",
            plan_id,
        )
    except Exception:
        log_exc_swallow(log, "cb_gp_catalog: выборка не удалась")
        await callback.answer("⚠️ Не удалось загрузить каталог. Попробуйте ещё раз через минуту.", show_alert=True)
        return

    total = total or 0
    has_more = len(rows) > _CAT_PAGE_SIZE
    rows = rows[:_CAT_PAGE_SIZE]

    present_roles = sorted({r["role"] for r in present if r["role"] and r["role"] != EXISTING_ROLE})
    present_assets = sorted({r["asset_type"] for r in present if r["asset_type"]})

    kb = InlineKeyboardBuilder()

    if len(present_roles) > 1:
        role_row = InlineKeyboardBuilder()
        role_row.button(
            text=("• Все тематики" if role == _CAT_ANY else "Все тематики"),
            callback_data=GeoPresenceCb(
                action="catalog", plan_id=plan_id, item=_catalog_item(_CAT_ANY, asset, status)
            ),
        )
        for r in present_roles:
            label = infra_generator.ROLE_LIBRARY.get(r, {}).get("label", r)
            role_row.button(
                text=("• " if r == role else "") + str(label),
                callback_data=GeoPresenceCb(
                    action="catalog", plan_id=plan_id, item=_catalog_item(r, asset, status)
                ),
            )
        role_row.adjust(2)
        kb.attach(role_row)

    if len(present_assets) > 1:
        asset_row = InlineKeyboardBuilder()
        asset_labels = {"channel": "📡 Каналы", "group": "👥 Группы", "bot": "🤖 Боты"}
        asset_row.button(
            text=("• Все типы" if asset == _CAT_ANY else "Все типы"),
            callback_data=GeoPresenceCb(
                action="catalog", plan_id=plan_id, item=_catalog_item(role, _CAT_ANY, status)
            ),
        )
        for a in present_assets:
            asset_row.button(
                text=("• " if a == asset else "") + asset_labels.get(a, a),
                callback_data=GeoPresenceCb(
                    action="catalog", plan_id=plan_id, item=_catalog_item(role, a, status)
                ),
            )
        asset_row.adjust(3)
        kb.attach(asset_row)

    st_row = InlineKeyboardBuilder()
    st_row.button(
        text=("• Любой статус" if status == _CAT_ANY else "Любой статус"),
        callback_data=GeoPresenceCb(
            action="catalog", plan_id=plan_id, item=_catalog_item(role, asset, _CAT_ANY)
        ),
    )
    for st, label in _CAT_STATUS_LABELS.items():
        st_row.button(
            text=("• " if st == status else "") + label,
            callback_data=GeoPresenceCb(
                action="catalog", plan_id=plan_id, item=_catalog_item(role, asset, st)
            ),
        )
    st_row.adjust(3, 2)
    kb.attach(st_row)

    nav = InlineKeyboardBuilder()
    cur_item = _catalog_item(role, asset, status)
    if page > 0:
        nav.button(
            text="◀️",
            callback_data=GeoPresenceCb(
                action="catalog", plan_id=plan_id, item=cur_item, page=page - 1
            ),
        )
    if has_more:
        nav.button(
            text="▶️",
            callback_data=GeoPresenceCb(
                action="catalog", plan_id=plan_id, item=cur_item, page=page + 1
            ),
        )
    if page > 0 or has_more:
        nav.adjust(2)
        kb.attach(nav)

    tail = InlineKeyboardBuilder()
    tail.button(
        text="📥 Экспорт всего проекта",
        callback_data=GeoPresenceCb(action="export", plan_id=plan_id),
    )
    tail.button(
        text="◀️ К отчёту", callback_data=GeoPresenceCb(action="report", plan_id=plan_id)
    )
    tail.adjust(1)
    kb.attach(tail)

    # Список: ссылка там, где username реально встал; причина — там, где упало.
    lines = []
    for r in rows:
        mark = {"done": "✅", "failed": "❌", "pending": "⏳", "running": "🔄"}.get(
            r["status"], "•"
        )
        name = html.escape((r["planned_name"] or "—")[:38])
        uname = r["final_username"]
        if uname:
            link = f'\n     🔗 <a href="https://t.me/{uname}">@{html.escape(uname)}</a>'
        elif r["status"] == "done":
            link = "\n     <i>без юзернейма (приватный)</i>"
        else:
            link = ""
        avatar_note = (
            " · добавлен" if adopted_plan or r["role"] == EXISTING_ROLE else
            "" if (r["avatar_applied"] or r["status"] != "done") else " ⚠️ без аватара"
        )
        err = (
            f"\n     <i>{html.escape((r['error_message'] or '')[:70])}</i>"
            if r["status"] == "failed" and r["error_message"]
            else ""
        )
        city = html.escape(r["city"] or r["region"] or "—")
        lines.append(f"{mark} <b>{name}</b>{avatar_note}\n     📍 {city}{link}{err}")
    body = "\n\n".join(lines) if lines else "<i>Под фильтр ничего не подошло.</i>"

    filt_parts = []
    if role != _CAT_ANY:
        filt_parts.append(str(_presence_role_label(role)))
    if asset != _CAT_ANY:
        filt_parts.append({"channel": "каналы", "group": "группы", "bot": "боты"}[asset])
    if status != _CAT_ANY:
        filt_parts.append(_CAT_STATUS_LABELS[status])
    filt_line = " · ".join(filt_parts) if filt_parts else "все объекты"

    shown_from = page * _CAT_PAGE_SIZE + 1 if rows else 0
    shown_to = page * _CAT_PAGE_SIZE + len(rows)

    await _edit(
        callback,
        f"🗂 <b>Каталог проекта #{plan_id}</b>\n"
        f"{'─' * 28}\n"
        f"Фильтр: {html.escape(filt_line)}\n"
        f"Найдено: <b>{total}</b>"
        + (f" · показаны {shown_from}–{shown_to}" if rows else "")
        + f"\n{'─' * 28}\n\n{body}",
        markup=kb.as_markup(),
    )


# ── Каталог: пакетные операции ─────────────────────────────────────────────

# Подписи действий. Единый источник для меню, подтверждения и тоста — иначе
# кнопка обещает одно, а итог рапортует другое.
_BULK_LABELS: dict[str, str] = {
    "about": "описания",
    "avatar": "аватары",
    "both": "описания и аватары",
    "post_pin": "пост с закрепом",
    "admin": "назначение админа",
    "username": "доназначение юзернейма",
}


async def _bulk_counts(pool: asyncpg.Pool, plan_id: int, owner_id: int) -> dict:
    """Count only owner-created targets, never an attached channel."""
    row = await pool.fetchrow(
        "SELECT COUNT(*) AS applicable, "
        "       COUNT(*) FILTER (WHERE NOT t.avatar_applied) AS no_avatar, "
        "       COUNT(*) FILTER (WHERE t.final_username IS NULL) AS no_username "
        "FROM global_presence_targets t JOIN global_presence_plans p ON p.id=t.plan_id "
        "WHERE t.plan_id=$1 AND p.owner_id=$2 AND t.status='done' AND t.asset_type<>'bot' "
        "  AND t.role IS DISTINCT FROM '__existing_channel' "
        "  AND (p.geo_selection->>'channel_source') IS DISTINCT FROM 'existing'",
        plan_id, owner_id,
    )
    return dict(row) if row else {}


@router.callback_query(GeoPresenceCb.filter(F.action == "bulk_menu"))
async def cb_gp_bulk_menu(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    pool: asyncpg.Pool,
) -> None:
    plan_id = callback_data.plan_id
    plan = await db.get_global_presence_plan(pool, plan_id, callback.from_user.id)
    if not plan:
        await callback.answer("План не найден", show_alert=True)
        return
    await safe_answer(callback)

    try:
        counts = await _bulk_counts(pool, plan_id, callback.from_user.id)
    except Exception:
        log_exc_swallow(log, "cb_gp_bulk_menu: подсчёт целей не удался")
        await callback.answer("Не удалось посчитать объекты", show_alert=True)
        return
    applicable = counts.get("applicable") or 0
    no_avatar = counts.get("no_avatar") or 0
    no_username = counts.get("no_username") or 0

    kb = InlineKeyboardBuilder()
    if applicable:
        kb.button(
            text="📝 Обновить описания",
            callback_data=GeoPresenceCb(action="bulk_run", plan_id=plan_id, item="about"),
        )
        kb.button(
            text="🖼 Перерисовать аватары",
            callback_data=GeoPresenceCb(action="bulk_run", plan_id=plan_id, item="avatar"),
        )
        kb.button(
            text="🎨 Оформить всё",
            callback_data=GeoPresenceCb(action="bulk_run", plan_id=plan_id, item="both"),
        )
        kb.button(
            text="📌 Пост + закреп",
            callback_data=GeoPresenceCb(action="bulk_run", plan_id=plan_id, item="post_pin"),
        )
        kb.button(
            text="👑 Назначить админа",
            callback_data=GeoPresenceCb(action="bulk_run", plan_id=plan_id, item="admin"),
        )
        if no_username:
            # Кнопка показывается только когда есть кому доназначать: иначе она
            # обещала бы работу, которой нет.
            kb.button(
                text=f"🔗 Доназначить юзернейм ({no_username})",
                callback_data=GeoPresenceCb(
                    action="bulk_run", plan_id=plan_id, item="username"
                ),
            )
    kb.button(
        text="◀️ К отчёту", callback_data=GeoPresenceCb(action="report", plan_id=plan_id)
    )
    kb.adjust(2, 1, 2, 1, 1)

    if not applicable:
        body = (
            "В проекте пока нет созданных каналов и групп, к которым можно "
            "применить оформление."
        )
    else:
        gaps = []
        if no_avatar:
            gaps.append(f"без аватара: {no_avatar}")
        if no_username:
            gaps.append(f"без юзернейма: {no_username}")
        gaps_line = ("⚠️ " + ", ".join(gaps) + "\n") if gaps else ""
        body = (
            f"Объектов под применение: <b>{applicable}</b>\n{gaps_line}\n"
            "📝 <b>Описания</b> — заново применит описание каждого объекта "
            "(у каждого своё, по его городу и тематике).\n"
            "🖼 <b>Аватары</b> — новый набор картинок, по-прежнему разных.\n"
            "📌 <b>Пост + закреп</b> — опубликует пост по вашему шаблону "
            "(с подстановкой города) и закрепит его.\n"
            "👑 <b>Админ</b> — выдаст права указанному пользователю во всех "
            "объектах проекта.\n"
            "🔗 <b>Юзернейм</b> — доназначит имя тем, у кого его не встало.\n\n"
            "<i>Операции идут через общую очередь: аккаунты в карантине "
            "пропускаются, прогресс и повтор — как у остальных.</i>"
        )

    await _edit(
        callback,
        f"🧰 <b>Пакетные операции — проект #{plan_id}</b>\n{'─' * 28}\n{body}",
        markup=kb.as_markup(),
    )


async def _submit_bulk(
    pool: asyncpg.Pool,
    owner_id: int,
    plan_id: int,
    action: str,
    extra: dict | None = None,
) -> tuple[int | None, int, str]:
    """Поставить пакетную операцию. → (op_id, число целей, текст ошибки).

    op_id=None означает, что операция НЕ создана; текст ошибки обязан дойти до
    пользователя, иначе он будет ждать выполнения, которого не начнётся.
    """
    try:
        counts = await _bulk_counts(pool, plan_id, owner_id)
        n_targets = counts.get("no_username" if action == "username" else "applicable")
    except Exception:
        log_exc_swallow(log, "_submit_bulk: подсчёт целей не удался")
        return None, 0, "Не удалось посчитать объекты"

    n_targets = n_targets or 0
    if not n_targets:
        return None, 0, "Нет подходящих объектов"

    params: dict = {"plan_id": plan_id, "action": action}
    params.update(extra or {})
    if action in ("avatar", "both", "username"):
        # Сдвиг seed делает перерисовку осмысленной, а для username задаёт
        # ветвление аллокатора: без него повтор дал бы те же кандидаты.
        params["seed_shift"] = random.randrange(1, 10**6)

    try:
        op_id = await operation_bus.submit(
            pool, owner_id, "gp_bulk_apply", params, total_items=n_targets
        )
    except Exception as exc:
        log.error("_submit_bulk: постановка операции не удалась: %s", exc)
        return None, n_targets, "Не удалось поставить операцию в очередь"
    if not op_id:
        return None, n_targets, "Не удалось создать операцию"
    return op_id, n_targets, ""


@router.callback_query(GeoPresenceCb.filter(F.action == "bulk_run"))
async def cb_gp_bulk_run(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    plan_id = callback_data.plan_id
    action = callback_data.item or "both"
    if action not in _BULK_LABELS:
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return

    plan = await db.get_global_presence_plan(pool, plan_id, callback.from_user.id)
    if not plan:
        await callback.answer("План не найден", show_alert=True)
        return

    ready, reason = await infra_orchestrator.is_ready_for_op(pool, callback.from_user.id)
    if not ready:
        await callback.answer(f"🚫 {reason}", show_alert=True)
        return

    # Действия, требующие ввода, уходят в FSM — запускать их «пустыми» нельзя.
    if action == "post_pin":
        await safe_answer(callback)
        await state.set_state(GlobalPresenceFSM.entering_bulk_post)
        await state.update_data(bulk_plan_id=plan_id)
        await _edit(
            callback,
            "📌 <b>Пост с закрепом</b>\n"
            f"{'─' * 28}\n"
            "Введите текст поста. Плейсхолдеры подставятся для каждого объекта:\n"
            "  <code>{{CITY_NAME}}</code> — город (Москва, Сочи)\n"
            "  <code>{{CITY_GEN}}</code> — родительный (Москвы, Сочи)\n"
            "  <code>{{CITY_LOC}}</code> — предложный (Москве, Сочи)\n"
            "  <code>{{COUNTRY}}</code> — страна\n\n"
            "Пример:\n"
            "<code>Добро пожаловать! Здесь только новости {{CITY_GEN}}. "
            "Пишите в комментарии, что обсудить.</code>\n\n"
            "<i>Одинаковый текст в сотнях каналов — прямой спам-сигнал, "
            "поэтому подставляйте город.</i>",
            markup=_back_cancel_kb("bulk_menu", plan_id),
        )
        return

    if action == "admin":
        await safe_answer(callback)
        await state.set_state(GlobalPresenceFSM.entering_bulk_admin)
        await state.update_data(bulk_plan_id=plan_id)
        await _edit(
            callback,
            "👑 <b>Назначить админа</b>\n"
            f"{'─' * 28}\n"
            "Введите числовой Telegram ID пользователя, которому выдать права "
            "во всех объектах проекта.\n\n"
            "Права: публикация, приглашения, закрепы.\n\n"
            "⚠️ <b>Пользователь должен быть участником</b> каждого канала — "
            "Telegram не назначает админом того, кого нет в канале. "
            "Для остальных объектов операция честно вернёт ошибку.",
            markup=_back_cancel_kb("bulk_menu", plan_id),
        )
        return

    op_id, n_targets, err = await _submit_bulk(
        pool, callback.from_user.id, plan_id, action
    )
    if not op_id:
        await callback.answer(f"⚠️ {owner_error(err, html_escape=False)}", show_alert=True)
        return

    await callback.answer(
        f"✅ Операция #{op_id}: {_BULK_LABELS[action]} для {n_targets} объектов",
        show_alert=True,
    )
    await cb_gp_bulk_menu(callback, callback_data, pool)


@router.message(GlobalPresenceFSM.entering_bulk_post)
async def msg_gp_bulk_post(
    message: Message, state: FSMContext, pool: asyncpg.Pool
) -> None:
    text = (message.text or "").strip()
    if not text:
        await _reply(message, "⚠️ Текст поста не может быть пустым.", _cancel_kb())
        return
    if len(text) > 3000:
        await _reply(
            message, "⚠️ Слишком длинный пост (максимум 3000 символов).", _cancel_kb()
        )
        return

    sd = await state.get_data()
    plan_id = int(sd.get("bulk_plan_id") or 0)
    if not plan_id:
        await state.clear()
        await _reply(message, "⚠️ Сессия устарела. Откройте отчёт проекта заново.")
        return

    # Показываем, как текст развернётся на реальном объекте: иначе про
    # плейсхолдеры узнают уже по факту рассылки.
    sample = None
    try:
        sample = await pool.fetchrow(
            "SELECT t.* FROM global_presence_targets t JOIN global_presence_plans p ON p.id=t.plan_id "
            " WHERE t.plan_id=$1 AND p.owner_id=$2 AND t.status='done' AND t.asset_type<>'bot' "
            " AND t.role IS DISTINCT FROM '__existing_channel' "
            " AND (p.geo_selection->>'channel_source') IS DISTINCT FROM 'existing' ORDER BY t.id LIMIT 1",
            plan_id, message.from_user.id,
        )
    except Exception:
        log_exc_swallow(log, "msg_gp_bulk_post: выборка образца не удалась")

    op_id, n_targets, err = await _submit_bulk(
        pool, message.from_user.id, plan_id, "post_pin", {"post_template": text}
    )
    await state.clear()
    if not op_id:
        await _reply(message, f"⚠️ {html.escape(err)}", _cancel_kb())
        return

    preview = ""
    if sample is not None:
        rendered = render_pattern(text, dict(sample))
        preview = (
            f"\n\nПример для «{html.escape(sample['city'] or '—')}»:\n"
            f"<i>{html.escape(rendered[:200])}</i>"
        )

    kb = InlineKeyboardBuilder()
    kb.button(
        text="📊 Прогресс", callback_data=GeoPresenceCb(action="progress", plan_id=plan_id)
    )
    kb.button(
        text="🧰 Пакетные операции",
        callback_data=GeoPresenceCb(action="bulk_menu", plan_id=plan_id),
    )
    kb.adjust(1)
    await _reply(
        message,
        f"✅ <b>Операция #{op_id} поставлена</b>\n"
        f"Пост с закрепом для {n_targets} объектов.{preview}",
        kb.as_markup(),
    )


@router.message(GlobalPresenceFSM.entering_bulk_admin)
async def msg_gp_bulk_admin(
    message: Message, state: FSMContext, pool: asyncpg.Pool
) -> None:
    raw = (message.text or "").strip().lstrip("@")
    if not raw.isdigit():
        await _reply(
            message,
            "⚠️ Нужен числовой Telegram ID (не @username).\n"
            "Узнать ID можно через @userinfobot.",
            _cancel_kb(),
        )
        return
    admin_id = int(raw)

    sd = await state.get_data()
    plan_id = int(sd.get("bulk_plan_id") or 0)
    if not plan_id:
        await state.clear()
        await _reply(message, "⚠️ Сессия устарела. Откройте отчёт проекта заново.")
        return

    op_id, n_targets, err = await _submit_bulk(
        pool, message.from_user.id, plan_id, "admin", {"admin_user_id": admin_id}
    )
    await state.clear()
    if not op_id:
        await _reply(message, f"⚠️ {html.escape(err)}", _cancel_kb())
        return

    kb = InlineKeyboardBuilder()
    kb.button(
        text="📊 Прогресс", callback_data=GeoPresenceCb(action="progress", plan_id=plan_id)
    )
    kb.button(
        text="🧰 Пакетные операции",
        callback_data=GeoPresenceCb(action="bulk_menu", plan_id=plan_id),
    )
    kb.adjust(1)
    await _reply(
        message,
        f"✅ <b>Операция #{op_id} поставлена</b>\n"
        f"Назначение админа <code>{admin_id}</code> в {n_targets} объектах.\n\n"
        f"<i>Там, где пользователь не состоит в канале, Telegram откажет — "
        f"это попадёт в счётчик ошибок операции.</i>",
        kb.as_markup(),
    )



@router.callback_query(GeoPresenceCb.filter(F.action == "cancel_plan"))
async def cb_gp_cancel_plan(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    pool: asyncpg.Pool,
) -> None:
    """Cancel a running or queued global presence plan."""
    plan_id = callback_data.plan_id
    if not plan_id:
        await callback.answer("Укажите ID плана", show_alert=True)
        return

    try:
        plan = await db.get_global_presence_plan(pool, plan_id, callback.from_user.id)
    except Exception:
        log_exc_swallow(log, "cb_gp_cancel_plan: get_global_presence_plan failed")
        await callback.answer("⚠️ Не удалось загрузить план. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    if not plan:
        await callback.answer("План не найден", show_alert=True)
        return

    if plan["status"] in ("done", "cancelled", "failed"):
        await callback.answer(f"План уже {_run_status(plan['status'], masculine=True)}", show_alert=True)
        return

    try:
        ok = await db.cancel_global_presence_plan(pool, plan_id, callback.from_user.id)
    except Exception:
        log_exc_swallow(log, "cb_gp_cancel_plan: cancel failed")
        await callback.answer("⚠️ Не удалось отменить план. Попробуйте ещё раз через минуту.", show_alert=True)
        return

    if not ok:
        await callback.answer("Не удалось отменить план", show_alert=True)
        return

    await callback.answer("🚫 План отменён")
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Мои планы", callback_data=GeoPresenceCb(action="plans_list"))
    kb.button(
        text="📊 Прогресс",
        callback_data=GeoPresenceCb(action="progress", plan_id=plan_id),
    )
    kb.adjust(2)
    await _edit(
        callback,
        f"🚫 <b>План гео-сети #{plan_id} отменён</b>\n\n"
        f"Незавершённые операции остановлены.\n"
        f"Уже созданные каналы/группы остаются активными.",
        markup=kb.as_markup(),
    )


# ── Plans List ─────────────────────────────────────────────────────────────


@router.callback_query(GeoPresenceCb.filter(F.action == "plans_list"))
async def cb_gp_plans_list(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    try:
        plans = await db.get_global_presence_plans(pool, callback.from_user.id, limit=8)
    except Exception:
        log_exc_swallow(log, "cb_gp_plans_list: get_global_presence_plans failed")
        plans = []
    if not plans:
        kb = InlineKeyboardBuilder()
        kb.button(text="➕ Создать план", callback_data=GeoPresenceCb(action="menu"))
        kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="cancel"))
        kb.adjust(1)
        await _edit(
            callback,
            "🌍 <b>Гео-сеть — фабрика присутствия</b>\n\n"
            "У вас ещё нет планов присутствия.\n"
            "Нажмите «Создать план» чтобы начать.",
            markup=kb.as_markup(),
        )
        return

    import re as _re
    import json as _json

    status_emoji = {
        "queued": "⏳",
        "running": "⚡",
        "done": "✅",
        "failed": "❌",
        "cancelled": "🚫",
        "draft": "📝",
    }
    kb = InlineKeyboardBuilder()
    for plan in plans:
        emoji = status_emoji.get(plan["status"], "❓")
        geo_sel = (
            plan["geo_selection"]
            if isinstance(plan["geo_selection"], dict)
            else _json.loads(plan["geo_selection"] or "{}")
        )
        count = geo_sel.get("count", "?")
        # Strip {{PLACEHOLDER}} syntax from name_pattern for cleaner display
        display_name = _re.sub(
            r"\{\{[^}]+\}\}", "[город]", plan["name_pattern"] or ""
        ).strip()[:24]
        label = f"{emoji} #{plan['id']} — {display_name} ({count} городов)"
        kb.button(
            text=label,
            callback_data=GeoPresenceCb(action="progress", plan_id=plan["id"]),
        )
    kb.button(text="➕ Новый план", callback_data=GeoPresenceCb(action="menu"))
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="cancel"))
    kb.adjust(1)

    await _edit(
        callback,
        "🌍 <b>Гео-сеть — Мои планы</b>\n\n"
        "Нажмите на план для просмотра прогресса:",
        markup=kb.as_markup(),
    )


# ── Все объекты по ВСЕМ проектам (кросс-проектный обзор из меню) ─────────────
# Отличие от per-plan каталога (action="catalog", открывается из отчёта плана):
# здесь — единая база по всем проектам владельца с фильтрами тип/проект/регион.

_OBJ_TYPE_LABELS = {
    "channel": "📡 Каналы",
    "group": "👥 Группы",
    "bot": "🤖 Боты",
}


@router.callback_query(GeoPresenceCb.filter(F.action == "objects"))
async def cb_gp_objects(
    callback: CallbackQuery,
    callback_data: GeoPresenceCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    uid = callback.from_user.id
    # item = фильтр типа ("" = все); plan_id = фильтр проекта (0 = все);
    # page = индекс региона в отсортированном списке (0 = все регионы).
    type_filter = callback_data.item or ""
    plan_filter = callback_data.plan_id or 0
    region_idx = callback_data.page or 0
    try:
        counts = await db.get_owner_presence_type_counts(pool, uid, status="done")
        regions = await db.get_owner_presence_regions(pool, uid, status="done")
        region_filter = regions[region_idx - 1] if 0 < region_idx <= len(regions) else None
        objs = await db.get_owner_presence_objects(
            pool, uid, asset_type=type_filter or None,
            plan_id=plan_filter or None, region=region_filter, status="done", limit=15,
        )
        plans = await db.get_global_presence_plans(pool, uid, limit=6)
    except Exception:
        log_exc_swallow(log, "cb_gp_objects: query failed")
        counts, objs, plans, regions, region_filter = {}, [], [], [], None

    total = sum(counts.values())

    def _cb(**over):
        """callback этого экрана с сохранением текущих фильтров."""
        base = {"action": "objects", "item": type_filter, "plan_id": plan_filter, "page": region_idx}
        base.update(over)
        return GeoPresenceCb(**base)

    kb = InlineKeyboardBuilder()
    # Тип (сохраняет проект+регион)
    kb.button(text=("✅ " if not type_filter else "") + f"Все ({total})", callback_data=_cb(item=""))
    for atype, n in sorted(counts.items()):
        lbl = _OBJ_TYPE_LABELS.get(atype, atype)
        kb.button(text=("✅ " if type_filter == atype else "") + f"{lbl} ({n})", callback_data=_cb(item=atype))
    # Проект (сохраняет тип+регион) — при >1 проекте
    if len(plans) > 1:
        kb.button(text=("✅ " if not plan_filter else "") + "🗂 Все проекты", callback_data=_cb(plan_id=0))
        import re as _re2
        for p in plans:
            pname = _re2.sub(r"\{\{[^}]+\}\}", "", p["name_pattern"] or "").strip()[:16] or f"#{p['id']}"
            kb.button(text=("✅ " if plan_filter == p["id"] else "") + f"📁 {pname}", callback_data=_cb(plan_id=p["id"]))
    # Регион (сохраняет тип+проект) — при >1 регионе, показываем первые 6
    if len(regions) > 1:
        kb.button(text=("✅ " if not region_idx else "") + "📍 Все регионы", callback_data=_cb(page=0))
        for i, rname in enumerate(regions[:6], start=1):
            kb.button(text=("✅ " if region_idx == i else "") + f"📍 {rname[:14]}", callback_data=_cb(page=i))
    kb.button(text="📋 Мои планы", callback_data=GeoPresenceCb(action="plans_list"))
    kb.button(text="◀️ Назад", callback_data=GeoPresenceCb(action="menu"))
    kb.adjust(1, 3, 2, 2, 1, 1)

    active = []
    if type_filter:
        active.append(_OBJ_TYPE_LABELS.get(type_filter, type_filter))
    if region_filter:
        active.append(f"📍 {region_filter}")
    active_line = ("Фильтр: " + " · ".join(active) + "\n") if active else ""

    if not objs:
        body = "По текущему фильтру объектов нет.\nСоздайте план присутствия или смягчите фильтр."
    else:
        lines = []
        for o in objs:
            emoji = {"channel": "📡", "group": "👥", "bot": "🤖"}.get(o["asset_type"], "•")
            uname = f"@{o['planned_username']}" if o.get("planned_username") else "—"
            region = o.get("region") or o.get("city") or ""
            name = (o.get("planned_name") or "").strip()[:28]
            lines.append(
                f"{emoji} <b>{html.escape(name)}</b> · <code>{html.escape(uname)}</code>"
                + (f" · {html.escape(str(region))}" if region else "")
            )
        shown = len(objs)
        more = (f"\n\n<i>Показаны последние {shown}</i>") if shown >= 15 else ""
        body = "\n".join(lines) + more

    await _edit(
        callback,
        "🌍 <b>Гео-сеть — Все объекты</b>\n\n"
        f"Всего создано: <b>{total}</b>\n"
        f"{active_line}\n"
        f"{body}",
        markup=kb.as_markup(),
    )


# ── Navigation ─────────────────────────────────────────────────────────────


@router.callback_query(GeoPresenceCb.filter(F.action == "back_to_geo"))
async def cb_gp_back_geo(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.choosing_geo)
    await _show_geo_step(callback, state)


@router.callback_query(GeoPresenceCb.filter(F.action == "back_to_uname"))
async def cb_gp_back_uname(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.entering_username_pattern)
    sd = await state.get_data()
    await _show_username_pattern_step(
        callback, state, prefill=sd.get("username_pattern")
    )


@router.callback_query(GeoPresenceCb.filter(F.action == "back_to_tpl"))
async def cb_gp_back_tpl(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.choosing_template)
    await _show_template_step(callback, state, pool)


@router.callback_query(GeoPresenceCb.filter(F.action == "back_to_acc"))
async def cb_gp_back_acc(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.choosing_accounts)
    await _show_accounts_step(callback, state, pool)


@router.callback_query(GeoPresenceCb.filter(F.action == "back_to_preview"))
async def cb_gp_back_preview(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    await state.set_state(GlobalPresenceFSM.previewing)
    await _show_preview(callback, state, pool)


@router.callback_query(GeoPresenceCb.filter(F.action == "cancel"))
async def cb_gp_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.clear()
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Операции", callback_data=BmCb(action="operations"))
    kb.button(text="🌍 Мои планы", callback_data=GeoPresenceCb(action="plans_list"))
    kb.adjust(2)
    await _edit(
        callback, "❌ <b>Гео-сеть — фабрика присутствия</b> — отменено.", markup=kb.as_markup()
    )
