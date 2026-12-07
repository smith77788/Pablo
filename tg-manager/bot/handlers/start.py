import asyncio
from datetime import datetime, timezone

from aiogram import Router, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery
import html
import asyncpg
from bot.keyboards import main_menu
from bot.utils.subscription import get_plan, PLAN_EMOJIS, is_platform_admin, plan_name_ru
from database import db
from bot.callbacks import (
    BotCb,
    BmCb,
    AccCb,
    ChanCb,
    GroupFCb,
    ProxyCb,
    VisCb,
    PromoCb,
    CompCb,
    ChanFactCb,
    EcoCb,
    ClustMCb,
    WarmupCb,
    ParserCb,
    HealthCb,
    MassOpCb,
    MassPubCb,
    AssetTplCb,
    SubCb,
    StrikeCb,
    GeoPresenceCb,
    AiCb,
    WorkspaceCb,
    RefCb,
    TopoCb,
    RegCb,
    DmCb,
    QuickPostCb,
    SpinCb,
    OnbCb,
    VaultCb,
)
from bot.handlers.admin import notify_new_platform_user
from services.logger import log_exc_swallow
import logging
from bot.utils.op_helpers import safe_answer, terminal_kb
from bot.utils.owner_error import owner_error

log = logging.getLogger(__name__)

router = Router()


async def _record_reentry_safe(pool, uid: int, days_absent: float) -> None:
    try:
        from services import behavioral_engine

        await behavioral_engine.record_reentry(pool, uid, "platform", uid, days_absent)
    except Exception as e:
        log.debug("record_reentry failed: %s", e)


def _build_version() -> str:
    """Версия сборки — коммит, который сейчас развёрнут.

    Раньше здесь была строка «2026.06.06-r36», которую никто не менял: /version
    полгода показывал одно и то же, а deploy_notifier, сверяющий версию с
    deploy_log, считал каждый новый деплой уже объявленным.
    """
    import os
    sha = (os.getenv("RAILWAY_GIT_COMMIT_SHA") or os.getenv("GIT_COMMIT_SHA") or "")[:7]
    return sha or "dev"


BUILD_VERSION = _build_version()


@router.message(Command("version"))
async def cmd_version(message: Message) -> None:
    await message.answer(
        f"🔖 <b>Infragram OS</b>, сборка <code>{BUILD_VERSION}</code>", parse_mode="HTML"
    )


@router.message(Command("dbdiag"))
async def cmd_dbdiag(message: Message, pool: asyncpg.Pool) -> None:
    """Диагностика БД по запросу (только админ): к какой базе подключены и сколько
    в ней записей — прямо в чат, без копания в логах Railway. Read-only."""
    if not is_platform_admin(message.from_user.id):
        return
    try:
        dbname = await pool.fetchval("SELECT current_database()")
        host = await pool.fetchval("SELECT inet_server_addr()::text")
    except Exception as e:
        await message.answer(f"❌ Не удалось опросить БД: {owner_error(e)}", reply_markup=terminal_kb())
        return
    lines = ["🗄 <b>Диагностика БД</b>", f"подключены к: <code>{dbname}</code>",
             f"host: <code>{host}</code>", ""]
    for t in ("tg_accounts", "user_proxies", "operation_queue",
              "managed_channels", "managed_bots", "users", "unified_contacts"):
        try:
            n = await pool.fetchval(f"SELECT count(*) FROM {t}")
            lines.append(f"{t}: <b>{n}</b>")
        except Exception:
            lines.append(f"{t}: <i>нет таблицы</i>")
    # Все базы в инстансе + размеры: если данные лежат в другой базе того же
    # Postgres (частый случай — приложение уехало на пустую 'postgres'), сразу
    # видно по размеру, и «восстановление» = поправить DATABASE_URL.
    lines.append("")
    lines.append("<b>Все базы в этом Postgres:</b>")
    try:
        rows = await pool.fetch(
            "SELECT datname, pg_size_pretty(pg_database_size(datname)) AS sz "
            "FROM pg_database WHERE datistemplate=false ORDER BY pg_database_size(datname) DESC")
        for r in rows:
            mark = " 👈 сюда подключены" if r["datname"] == dbname else ""
            lines.append(f"• <code>{r['datname']}</code> — {r['sz']}{mark}")
    except Exception as e:
        lines.append(f"<i>не удалось перечислить базы: {e}</i>")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    current = await state.get_state()
    if current is None:
        await message.answer(
            "Нет активного действия для отмены.",
            reply_markup=main_menu(is_admin=is_platform_admin(message.from_user.id)),
        )
        return
    await state.clear()
    await message.answer(
        "❌ Действие отменено.",
        reply_markup=main_menu(is_admin=is_platform_admin(message.from_user.id)),
    )


_ONBOARD_MARK = {True: "✅", False: "▫️"}


async def _onboarding_message(pool: asyncpg.Pool, uid: int):
    """Чеклист онбординга для /start: (текст, клавиатура) или None, если
    пользователь уже получил первый результат или чеклист недоступен."""
    try:
        from services import onboarding

        d = await onboarding.load_checklist(pool, uid)
    except Exception:
        log_exc_swallow(log, "Не удалось собрать чеклист онбординга для /start")
        return None
    if not d or d.get("activated") or not d.get("steps"):
        return None
    if d.get("needs_goal") and d.get("goals"):
        return _onboarding_goal_message(d)
    from html import escape
    from aiogram.types import WebAppInfo
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.handlers.botmother_menu import _valid_mini_app_url
    from config import MINI_APP_URL

    lines = []
    for st in d["steps"]:
        mark = "👉" if st["id"] == d.get("next_step") else _ONBOARD_MARK[bool(st["done"])]
        opt = (" <i>(рекомендуем)</i>" if st.get("recommended")
               else " <i>(необязательно)</i>" if st.get("optional") else "")
        lines.append(f"{mark} {escape(st['title'])}{opt}")
    nxt = next((st for st in d["steps"] if st["id"] == d.get("next_step")), None)
    hint = f"\n\n<i>{escape(nxt['hint'])}</i>" if nxt and nxt.get("hint") else ""
    text = (
        "👋 <b>Добро пожаловать в Infragram!</b>\n\n"
        "Система управления Telegram-аккаунтами, каналами и ботами.\n\n"
        f"🚀 <b>Быстрый старт</b> · {d['done']}/{d['total']}\n"
        + "\n".join(lines) + hint +
        "\n\n<i>Удобнее всего — в приложении: там каждый шаг в один тап.</i>"
    )
    kb = InlineKeyboardBuilder()
    url = _valid_mini_app_url(MINI_APP_URL)
    if url:
        kb.button(text="🚀 Открыть быстрый старт", web_app=WebAppInfo(url=f"{url}#onboarding"))
    acc_step = next((st for st in d["steps"] if st["id"] == "accounts"), None)
    if acc_step and not acc_step["done"]:
        kb.button(text="📱 Подключить аккаунт здесь", callback_data=AccCb(action="add"))
    bot_step = next((st for st in d["steps"] if st["id"] == "bot"), None)
    if bot_step and not bot_step["done"]:
        kb.button(text="🤖 Подключить бота здесь", callback_data=BotCb(action="add"))
    vault_step = next((st for st in d["steps"] if st["id"] == "vault"), None)
    if vault_step and not vault_step["done"]:
        kb.button(text="🗄 Подключить Хранилище диалогов",
                  callback_data=VaultCb(a="how"))
    plan_step = next((st for st in d["steps"] if st["id"] == "plan"), None)
    if plan_step and not plan_step["done"] and plan_step.get("action"):
        kb.button(text="💳 Подписка", callback_data=SubCb(action="menu"))
    if d.get("goals"):
        title = next((g["title"] for g in d["goals"] if g["key"] == d.get("goal")), "")
        kb.button(text=f"🎯 Цель: {title} · сменить" if title else "🎯 Сменить цель",
                  callback_data=OnbCb(action="change"))
    kb.button(text="🏠 Все разделы", callback_data=BmCb(action="main"))
    kb.adjust(1)
    return text, kb.as_markup()


def _onboarding_goal_message(d: dict):
    """Первый вопрос новичку — зачем он пришёл. От ответа зависит путь
    чеклиста: продавцу через бота не нужны аккаунт и прокси."""
    from html import escape
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    lines = [f"{escape(g['title'])} — <i>{escape(g['desc'])}</i>" for g in d["goals"]]
    text = (
        "👋 <b>Добро пожаловать в Infragram!</b>\n\n"
        "🚀 <b>Зачем вы пришли?</b> Выберите цель — покажу короткий путь "
        "именно к ней. Сменить можно в любой момент.\n\n" + "\n".join(lines)
    )
    kb = InlineKeyboardBuilder()
    for g in d["goals"]:
        kb.button(text=g["title"], callback_data=OnbCb(action="goal", g=g["key"]))
    kb.button(text="🏠 Все разделы", callback_data=BmCb(action="main"))
    kb.adjust(1)
    return text, kb.as_markup()


@router.callback_query(OnbCb.filter(F.action == "goal"))
async def cb_onboarding_goal(call: CallbackQuery, callback_data: OnbCb, pool: asyncpg.Pool) -> None:
    from services import onboarding

    uid = call.from_user.id
    if callback_data.g not in onboarding.GOAL_KEYS:
        await safe_answer(call, "Такой цели нет — откройте /start заново", show_alert=True)
        return
    try:
        await onboarding.set_goal(pool, uid, callback_data.g)
    except Exception:
        log_exc_swallow(log, "Не удалось сохранить цель онбординга")
        await safe_answer(call, "Не получилось сохранить цель, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(call)
    msg = await _onboarding_message(pool, uid)
    if msg is None:
        # Результат уже есть — чеклиста нет, ведём в общее меню.
        await call.message.answer("Цель сохранена.",
                                  reply_markup=main_menu(is_admin=is_platform_admin(uid)))
        return
    text, kb = msg
    try:
        await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        await call.message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(OnbCb.filter(F.action == "change"))
async def cb_onboarding_change(call: CallbackQuery, pool: asyncpg.Pool) -> None:
    from services import onboarding

    try:
        d = await onboarding.load_checklist(pool, call.from_user.id)
    except Exception:
        log_exc_swallow(log, "Не удалось собрать чеклист онбординга")
        await safe_answer(call, "Не получилось открыть выбор, попробуйте /start", show_alert=True)
        return
    await safe_answer(call)
    text, kb = _onboarding_goal_message(d)
    try:
        await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        await call.message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(CommandStart())
async def cmd_start(message: Message, pool: asyncpg.Pool) -> None:
    from services.inline_catalog import BY_START, SHARE_START_PARAMS, is_preview_start, is_workspace_start

    args = (message.text or "").split(maxsplit=1)
    start_param = args[1].strip() if len(args) > 1 else ""
    # Share cards are public, but opening their workflows is a private bot action.
    if (start_param in SHARE_START_PARAMS or is_preview_start(start_param)
            or is_workspace_start(start_param)) and message.chat.type != "private":
        return

    uid = message.from_user.id
    admin = is_platform_admin(uid)

    # Parallel: blocked check + user info + bots list (all independent reads)
    try:
        blocked_val, existing, bots = await asyncio.gather(
            pool.fetchval("SELECT 1 FROM blocked_users WHERE user_id=$1", uid),
            db.get_user_info(pool, uid),
            db.get_bots(pool, uid),
            return_exceptions=True,
        )
    except Exception:
        blocked_val, existing, bots = None, None, []

    if isinstance(blocked_val, BaseException):
        log_exc_swallow(log, "Не удалось проверить блокировку пользователя")
        blocked_val = None
    if isinstance(existing, BaseException):
        existing = None
    if isinstance(bots, BaseException):
        bots = []

    if blocked_val:
        await message.answer("⛔️ Ваш аккаунт заблокирован. Обратитесь в поддержку.")
        return

    is_new = existing is None

    async def _register() -> None:
        try:
            created = await db.register_or_update_user(
                pool, uid, message.from_user.username, message.from_user.first_name or "",
            )
        except Exception:
            log_exc_swallow(log, "Не удалось зарегистрировать или обновить пользователя")
            return
        if created is True:
            try:
                await notify_new_platform_user(
                    message.bot, pool, uid, message.from_user.username, message.from_user.first_name or "",
                )
            except Exception:
                log_exc_swallow(log, "Не удалось оповестить о новой регистрации")

    # Новичку регистрация нужна ДО всего остального (реферал, онбординг).
    # Вернувшемуся владельцу она — просто отметка last_seen: идёт одной пачкой
    # с подсчётами сводки ниже, а не отдельным походом в базу перед ними.
    register_task = None
    if is_new or not bots:
        await _register()
    else:
        from services.bg_tasks import spawn as _spawn_bg  # strong-ссылка (класс #14)
        register_task = _spawn_bg(_register(), name="start_register")

    try:
        if existing and (existing.get("last_seen") or existing.get("last_active")):
            # Record reentry if user was absent 7+ days
            last = existing.get("last_seen") or existing.get("last_active")
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            days_absent = (datetime.now(timezone.utc) - last).total_seconds() / 86400
            if days_absent >= 7:
                from services.bg_tasks import spawn  # strong-ссылка (класс #14)
                spawn(_record_reentry_safe(pool, uid, days_absent))
    except Exception:
        log_exc_swallow(log, "Не удалось обработать вход пользователя")

    if is_workspace_start(start_param):
        from bot.handlers.inline_workspace import open_workspace
        await open_workspace(message, start_param, pool)
        return

    if is_preview_start(start_param):
        from bot.handlers.share_cards import open_card_preview
        await open_card_preview(message, start_param)
        return

    # These public share-card links only open a UI; they never initiate payment.
    if start_param == "share_app":
        await cmd_app(message)
        return
    if start_param == "share_plans":
        from bot.handlers.subscription import cmd_subscription
        await cmd_subscription(message, pool)
        return

    if start_param == "share_ops":
        await cmd_app(message, prefer_workcenter=True)
        return
    if start_param == "share_guard":
        from aiogram.utils.keyboard import InlineKeyboardBuilder
        from bot.callbacks import GuardCb
        kb = InlineKeyboardBuilder()
        kb.button(text="🛡 Открыть настройки модерации", callback_data=GuardCb(action="menu"))
        await message.answer("Выберите свой чат в меню модерации. Эта кнопка ничего не удаляет.",
                             reply_markup=kb.as_markup())
        return

    card = BY_START.get(start_param)
    if card and card.route:
        await _open_shared_app_section(message, card)
        return

    # pay_<plan> → redirect to subscription screen
    if start_param.startswith("pay_"):
        from aiogram.utils.keyboard import InlineKeyboardBuilder
        from bot.handlers.subscription import valid_period
        plan_key = start_param[4:]  # e.g. "paid_3m"
        # Срок, выбранный в мини-аппе, ведёт сразу к выбору способа оплаты этого
        # срока. Раньше диплинк показывал «Тариф: PAID_3M» и отправлял в общее
        # меню, где срок выбирался заново.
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
        return

    # about → описание проекта. Ссылку с этим параметром кладём в готовое
    # сообщение «переслать знакомому»: получатель открывает описание сам.
    if start_param == "about":
        from bot.handlers.about import _send_intro as _about_intro

        await _about_intro(message)
        return

    # inv_XXXXXX → referral code (only for new users)
    if is_new and start_param.startswith("inv_"):
        try:
            referrer_id = await db.get_user_by_referral_code(pool, start_param)
            if referrer_id and referrer_id != uid:
                recorded = await db.record_platform_referral(pool, referrer_id, uid)
                if recorded:
                    await db.give_welcome_bonus(pool, uid, message.bot)
        except Exception as e:
            log.warning("Referral processing error: %s", e)

    # bots already fetched in parallel above
    bot_count = len(bots)

    if not bot_count:
        # Новичок: ведём по тому же чеклисту, что и мини-апп, — от аккаунта до
        # первого результата. Раньше здесь были только «пути через /menu» про
        # бота по токену, без чеклиста и без двери в мини-апп (D21).
        onboard = await _onboarding_message(pool, uid)
        if onboard:
            text, kb = onboard
            await message.answer(text, parse_mode="HTML", reply_markup=kb)
            return
        await message.answer(
            "👋 <b>Добро пожаловать в Infragram!</b>\n"
            "Боты, каналы, группы и аккаунты Telegram — в одном месте.\n\n"
            "<b>С чего начать</b>\n"
            "🤖 <b>Бот</b> — нажмите «➕ Добавить бота» и вставьте токен от @BotFather. "
            "Дальше рассылки, аудитория, автоответы и CRM.\n"
            "📡 <b>Каналы</b> — /menu → 📡 Каналы и боты: импорт, создание, "
            "публикация во все каналы сразу.\n"
            "📱 <b>Аккаунты</b> — /menu → 📱 Аккаунты: создание каналов и групп, "
            "вступление, публикация.\n\n"
            "Все разделы — /menu, справка — /help\n"
            f"<i>Ваш ID: <code>{uid}</code></i>",
            parse_mode="HTML",
            reply_markup=main_menu(is_admin=admin),
        )
        return

    total_aud = sum(b["audience_count"] for b in bots if "audience_count" in b.keys())

    async def _active_broadcasts() -> int:
        try:
            bot_ids = [b["bot_id"] for b in bots]
            return (
                await pool.fetchval(
                    "SELECT COUNT(*) FROM broadcasts WHERE bot_id = ANY($1::bigint[]) AND status IN ('pending', 'running')",
                    bot_ids,
                )
                or 0
            )
        except Exception:
            log_exc_swallow(log, "Не удалось получить количество активных рассылок")
            return 0

    # Итог недели одной строкой — тот же расчёт, что «📊 Итоги»: вернувшийся
    # владелец первым видит результат, а не только число ботов. Ограничен по
    # времени и глушится: /start не должен ждать медленную базу.
    async def _result_line() -> str:
        try:
            from services import results_summary as _rs

            _sum = await asyncio.wait_for(
                _rs.compute(pool, uid, 7, with_attention=False), 3)
            return f"\n📊 {_rs.one_line(_sum)}"
        except Exception:
            log_exc_swallow(log, "/start: итоги недели не посчитались")
            return ""

    # Счётчик рассылок, итоги недели и отметка входа независимы — разом.
    active_broadcasts, result_line = await asyncio.gather(
        _active_broadcasts(), _result_line())
    if register_task is not None:
        await register_task

    stats_lines = [
        f"🤖 Ботов: <b>{bot_count}</b>",
        f"👥 Аудитория: <b>{total_aud}</b> чел.",
    ]
    if active_broadcasts:
        stats_lines.append(f"📢 Активных рассылок: <b>{active_broadcasts}</b>")
    summary = " · ".join(stats_lines[:2])
    extra = f"\n{stats_lines[2]}" if active_broadcasts else ""

    from bot.handlers.botmother_menu import send_main_menu
    await send_main_menu(message,
        f"{summary}{extra}{result_line}\n"
        f"<i>Infragram OS · v{BUILD_VERSION} · Ваш ID: <code>{uid}</code></i>")


@router.callback_query(BotCb.filter(F.action == "help"))
async def cb_help(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    uid = callback.from_user.id
    try:
        plan = await get_plan(pool, uid)
    except Exception:
        log_exc_swallow(log, "Не удалось получить план пользователя для /help callback")
        plan = "free"
    emoji = PLAN_EMOJIS.get(plan, "🆓")

    from aiogram.utils.keyboard import InlineKeyboardBuilder

    kb = InlineKeyboardBuilder()
    kb.button(text="🏠 Главное меню", callback_data=BotCb(action="main"))

    text = (
        f"❓ <b>Справка Infragram OS</b>\n\n"
        f"Ваш план: <b>{emoji} {plan_name_ru(plan)}</b>\n\n"
        f"<b>📋 Команды:</b>\n"
        f"/start — главное меню\n"
        f"/subscription — подписка и оплата\n"
        f"/ranking — трекер позиций в поиске\n"
        f"/accounts — мои Telegram-аккаунты\n"
        f"/ops — операции и отчёты\n"
        f"/report — последние отчёты по операциям\n"
        f"/stats — статистика инфраструктуры\n"
        f"/cancel — отменить текущее действие\n\n"
        f"<b>🤖 Разделы бота (открываются из меню бота):</b>\n"
        f"• Аудитория — список пользователей\n"
        f"• Рассылка — сообщение всем\n"
        f"• Команды, Шаблоны, Авто-ответы\n"
        f"• Inbox — живой чат (💎 подписка)\n"
        f"• Цепочки — воронки (💎 подписка)\n"
        f"• CRM, SEO, Диплинки (💎 подписка)\n"
        f"• A/B тесты, Активность (💎 подписка)\n"
        f"• 📊 Позиции в поиске (💎 подписка)\n\n"
        f"<b>🌐 Сеть &amp; операции</b> — управление всеми ботами сразу\n"
        f"<b>📡 Операции с аккаунтами</b> — через личный Telegram-аккаунт"
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=kb.as_markup()
    )


@router.message(Command("help"))
async def cmd_help(message: Message, pool: asyncpg.Pool) -> None:
    uid = message.from_user.id
    admin = is_platform_admin(uid)
    try:
        plan = await get_plan(pool, uid)
    except Exception:
        log_exc_swallow(log, "Не удалось получить план пользователя для /help команды")
        plan = "free"
    emoji = PLAN_EMOJIS.get(plan, "🆓")

    text = (
        f"❓ <b>Справка Infragram OS</b>\n\n"
        f"Ваш план: <b>{emoji} {plan_name_ru(plan)}</b>\n\n"
        f"<b>📋 Команды:</b>\n"
        f"/start — главное меню\n"
        f"/subscription — подписка и оплата\n"
        f"/ranking — трекер позиций в поиске\n"
        f"/accounts — мои Telegram-аккаунты\n"
        f"/ops — операции и отчёты\n"
        f"/report — последние отчёты по операциям\n"
        f"/stats — статистика инфраструктуры\n"
        f"/cancel — отменить текущее действие\n\n"
        f"<b>🤖 Разделы бота:</b>\n"
        f"Добавьте бота → выберите из списка → откроется меню:\n"
        f"• Аудитория, Рассылка, Команды, Шаблоны, Авто-ответы\n"
        f"• Inbox, Цепочки, CRM, SEO, Диплинки (💎 подписка)\n"
        f"• A/B тесты, Активность, Мультигео (💎 подписка)\n"
        f"• 📊 Позиции в поиске Telegram (💎 подписка)\n\n"
        f"<b>🌐 Сеть &amp; операции</b> — управление всеми ботами сразу\n"
        f"<b>📡 Операции с аккаунтами</b> — через личный Telegram-аккаунт\n\n"
        f"💡 Все функции с замком 🔒 открываются через /subscription"
    )
    await message.answer(
        text, parse_mode="HTML", reply_markup=main_menu(is_admin=admin)
    )


@router.message(Command("stats"))
async def cmd_stats(message: Message, pool: asyncpg.Pool) -> None:
    """Show a real-data analytics summary: accounts, operations, queue, errors."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.callbacks import InfraCb

    uid = message.from_user.id

    # Accounts
    try:
        acc_total = await pool.fetchval(
            "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE", uid
        ) or 0
    except Exception:
        acc_total = 0

    try:
        acc_banned = await pool.fetchval(
            "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND acc_status IN ('banned','spamblock','deactivated')", uid
        ) or 0
    except Exception:
        acc_banned = 0

    try:
        acc_cooldown = await pool.fetchval(
            "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND cooldown_until > NOW()", uid
        ) or 0
    except Exception:
        acc_cooldown = 0

    # Operations stats
    try:
        op_stats = await pool.fetchrow(
            """SELECT
                   COUNT(*) FILTER (WHERE status='running')  AS running,
                   COUNT(*) FILTER (WHERE status='pending')  AS pending,
                   COUNT(*) FILTER (WHERE status='done'
                       AND finished_at > NOW() - INTERVAL '24h') AS done_24h,
                   -- 'partial' — «работа была, но не доведена»: отдельный
                   -- терминальный исход (см. services/op_status). Без своего
                   -- числа такая операция не попадала НИ в «завершено», НИ в
                   -- «ошибок».
                   COUNT(*) FILTER (WHERE status='partial'
                       AND finished_at > NOW() - INTERVAL '24h') AS partial_24h,
                   COUNT(*) FILTER (WHERE status='failed'
                       AND created_at > NOW() - INTERVAL '24h')  AS failed_24h,
                   COUNT(*) AS total
               FROM operation_queue WHERE owner_id=$1""",
            uid,
        )
    except Exception:
        op_stats = None

    # Recent errors from operation_audit
    try:
        errors_24h = await pool.fetchval(
            """SELECT COUNT(*) FROM operation_audit
               WHERE owner_id=$1 AND result != 'success'
               AND occurred_at > NOW() - INTERVAL '24h'""",
            uid,
        ) or 0
    except Exception:
        errors_24h = 0

    # Flood events 24h
    try:
        floods_24h = await pool.fetchval(
            """SELECT COUNT(*) FROM account_flood_log fl
               JOIN tg_accounts a ON a.id=fl.account_id
               WHERE a.owner_id=$1 AND fl.created_at > NOW() - INTERVAL '24h'""",
            uid,
        ) or 0
    except Exception:
        floods_24h = 0

    running = int(op_stats["running"] or 0) if op_stats else 0
    pending = int(op_stats["pending"] or 0) if op_stats else 0
    done_24h = int(op_stats["done_24h"] or 0) if op_stats else 0
    partial_24h = int(op_stats["partial_24h"] or 0) if op_stats else 0
    failed_24h = int(op_stats["failed_24h"] or 0) if op_stats else 0
    total_ops = int(op_stats["total"] or 0) if op_stats else 0

    # Pressure score
    try:
        from services import infra_pressure
        pressure = await infra_pressure.compute_pressure(pool, uid)
        p_emoji = pressure.get("level_emoji", "🟢")
        p_score = pressure.get("score", 0)
        p_label = pressure.get("level_label", "Норма")
        pressure_line = f"{p_emoji} Риск бана: <b>{p_score}/100</b> — {p_label}"
    except Exception:
        pressure_line = ""

    text = (
        "📊 <b>Статистика Infragram OS</b>\n\n"
        f"📱 <b>Аккаунты:</b>\n"
        f"   Активных: <b>{acc_total}</b>"
        + (f"  |  Забанено/спам: <b>{acc_banned}</b>" if acc_banned else "")
        + (f"  |  Кулдаун: <b>{acc_cooldown}</b>" if acc_cooldown else "")
        + "\n\n"
        f"⚙️ <b>Операции:</b>\n"
        f"   🔄 Активных: <b>{running}</b>  ⏳ Ожидают: <b>{pending}</b>\n"
        f"   ✅ Завершено (24ч): <b>{done_24h}</b>  ❌ Ошибок (24ч): <b>{failed_24h}</b>\n"
        # Строка только при ненулевом числе — см. тот же приём в /ops.
        + (f"   ⚠️ Частично (24ч): <b>{partial_24h}</b> — работа была, но не доведена\n"
           if partial_24h else "")
        + f"   Всего в очереди: <b>{total_ops}</b>\n\n"
        f"🛡 <b>Здоровье:</b>\n"
        f"   ⚡ Flood-событий (24ч): <b>{floods_24h}</b>\n"
        f"   📋 Ошибок операций (24ч): <b>{errors_24h}</b>\n"
        + (f"   {pressure_line}\n" if pressure_line else "")
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="📡 Аналитика инфраструктуры", callback_data=InfraCb(action="menu"))
    kb.button(text="📋 Очередь операций", callback_data=MassOpCb(action="queue", op_type="all", page=0))
    kb.button(text="📊 Отчёты по операциям", callback_data=BmCb(action="op_reports"))
    kb.adjust(1)
    await message.answer(text, parse_mode="HTML", reply_markup=kb.as_markup())


# ── /find — поиск функции по ключевому слову ─────────────────────────────────

_NAV_MAP: list[tuple[list[str], str, str]] = [
    (["instagram", "инстаграм", "инста"], "📸 Инстаграм · Общение и CRM", BmCb(action="instagram").pack()),
    # keywords, button_text, callback_data (packed via .pack() — точная арность!)
    (["пост", "опубликовать", "publish", "quick post"], "✍️ Быстрый пост", QuickPostCb(action="start").pack()),
    (["рассылка", "broadcast", "сообщение всем"], "📢 Рассылки & Связь", BmCb(action="comms").pack()),
    (["аккаунт", "аккаунты", "account", "телефон"], "📱 Аккаунты", AccCb(action="menu").pack()),
    (["бот", "боты", "мои боты", "bot"], "🤖 Мои боты", BotCb(action="list", page=0).pack()),
    (["канал", "каналы", "channel"], "📡 Каналы", ChanCb(action="menu").pack()),
    (["группа", "группы", "group"], "👥 Группы", GroupFCb(action="menu").pack()),
    (["прокси", "proxy", "vpn"], "🌐 Прокси", ProxyCb(action="menu").pack()),
    (["позиция", "позиции", "поиск", "ranking", "keyword"], "📊 Позиции в поиске", VisCb(action="dashboard").pack()),
    (["продвижение", "promo", "накрутка", "подписчики"], "🚀 Продвижение", PromoCb(action="menu").pack()),
    (["конкурент", "competitors", "analyse"], "🏆 Конкуренты", CompCb(action="menu").pack()),
    (["seo", "сео", "описание", "title"], "📈 SEO", ChanFactCb(action="seo_pick").pack()),
    (["экосистема", "ecosystem", "сеть"], "🌐 Экосистемы", EcoCb(action="menu").pack()),
    (["кластер", "cluster"], "🔗 Кластеры", ClustMCb(action="menu").pack()),
    (["разогрев", "warmup", "прогрев"], "🌡 Разогрев аккаунтов", WarmupCb(action="menu").pack()),
    (["парсер", "аудитория", "parser"], "🔍 Парсер аудитории", ParserCb(action="menu").pack()),
    (["здоровье", "health", "статус аккаунтов"], "❤️ Здоровье", HealthCb(action="menu").pack()),
    (["очередь", "операции", "queue", "задачи"], "📋 Очередь операций", MassOpCb(action="queue").pack()),
    (["публикация", "рассылка", "масспаблиш", "массовая публикация", "пост",
      "mass publish"], "📤 Публикация / рассылка", MassPubCb(action="menu").pack()),
    (["шаблон", "template"], "📄 Шаблоны", AssetTplCb(action="menu").pack()),
    (["подписка", "subscription", "тариф", "план", "оплата"], "💳 Подписка", SubCb(action="menu").pack()),
    (["жалобы", "жалоба", "strike", "страйк", "удар"], "⚔️ Массовые жалобы", StrikeCb(action="menu").pack()),
    (["присутствие", "presence", "global"], "🌍 Присутствие", GeoPresenceCb(action="menu").pack()),
    (["воронка", "funnel", "авторассылка"], "🔗 Воронки", BmCb(action="pick_bot_for", sub="fn").pack()),
    (["авто-ответ", "auto reply", "автоответ"], "💬 Авто-ответы", BmCb(action="pick_bot_for", sub="ar").pack()),
    (["ии", "ai", "искусственный интеллект", "ассистент"], "🤖 ИИ Помощник", AiCb(action="start").pack()),
    (["workspace", "пространство", "команда"], "🏢 Пространства", WorkspaceCb(action="menu").pack()),
    (["реферал", "реф", "referral"], "👥 Рефералы", RefCb(action="menu").pack()),
    (["топология", "topology", "карта"], "🗺️ Топология", TopoCb(action="menu").pack()),
    (["регистрация", "дата", "regdate", "возраст"], "🔍 Дата регистрации", RegCb(action="start").pack()),
    (["анализ", "analyse", "analyze"], "🔬 Полный анализ", RegCb(action="analyze_start").pack()),
    (["лс", "дм", "dm", "директ", "личное сообщение", "личные сообщения"], "📨 Кампании в ЛС", DmCb(action="menu").pack()),
    (["spin", "спин", "спинтакс", "spintax", "рандомизация", "синонимы", "уникализация"], "🎲 Spintax", SpinCb(action="menu").pack()),
]


async def _find_objects(pool, uid: int, query: str) -> list[dict]:
    """Свои объекты по запросу — тот же поиск, что строка «Ещё» в мини-аппе
    (services/mini_app_find.py). Сбой поиска не ломает поиск функций."""
    from services import mini_app_find as _fm
    q = _fm.clean_query(query)
    if pool is None or len(q) < _fm.MIN_QUERY:
        return []
    try:
        return (await _fm.find(pool, uid, q, per_group=3))["groups"]
    except Exception:
        log.warning("/find: поиск объектов не удался uid=%s", uid, exc_info=True)
        return []


def _found_objects_block(groups: list[dict], url: str):
    """Текст и кнопки найденных объектов. Кнопка открывает объект в мини-аппе
    (#obj:группа.id); без адреса мини-аппа остаётся только список."""
    from aiogram.types import WebAppInfo
    lines, buttons = [], []
    for g in groups:
        more = f" (ещё {g['total'] - len(g['items'])})" if g.get("has_more") else ""
        lines.append(f"\n<b>{html.escape(g['label'])}</b>{more}")
        for it in g["items"]:
            sub = f" · {html.escape(it['sub'])}" if it.get("sub") else ""
            lines.append(f"• {html.escape(it['title'])}{sub}")
            if url and len(buttons) < 8:
                icon = g["label"].split(" ", 1)[0]
                buttons.append((f"{icon} {it['title']}"[:60],
                                WebAppInfo(url=f"{url}#obj:{g['key']}.{it['id']}")))
    return "\n".join(lines), buttons


@router.message(Command("find"))
async def cmd_find(message: Message, pool: asyncpg.Pool | None = None) -> None:
    """Поиск по своим объектам (клиенты, сделки, боты, аккаунты…) и по функциям.

    Раньше /find искал только пункты меню: «/find Иван» отвечал «ничего не
    найдено», хотя Иван был в контактах и в сделках. Теперь сначала свои
    объекты — как строка поиска в amoCRM, — потом разделы."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    raw = (message.text or "").strip()
    query = raw.removeprefix("/find").strip().lower()

    if not query:
        await message.answer(
            "🔍 <b>Поиск</b>\n\n"
            "Введите: <code>/find [слово]</code> — найду клиентов, сделки, ботов, "
            "аккаунты, каналы и разделы бота.\n\n"
            "Примеры:\n"
            "<code>/find Иван</code>\n"
            "<code>/find рассылка</code>\n"
            "<code>/find аккаунт</code>\n"
            "<code>/find позиции</code>\n"
            "<code>/find прокси</code>",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return

    matches: list[tuple[str, str]] = []
    for keywords, label, cb_str in _NAV_MAP:
        if any(kw in query or query in kw for kw in keywords):
            matches.append((label, cb_str))

    raw_query = raw.removeprefix("/find").strip()
    groups = await _find_objects(pool, message.from_user.id, raw_query) if message.from_user else []

    if not matches and not groups:
        await message.answer(
            f"🔍 По запросу «{html.escape(query)}» ничего не найдено: ни среди ваших "
            "клиентов, сделок, ботов и аккаунтов, ни среди разделов.\n\n"
            "Попробуйте другое слово или откройте меню: /menu",
            parse_mode="HTML", reply_markup=terminal_kb(),
        )
        return

    from config import MINI_APP_URL as _MINI_APP_URL
    from bot.handlers.botmother_menu import _valid_mini_app_url
    text_objs, obj_buttons = _found_objects_block(groups, _valid_mini_app_url(_MINI_APP_URL))

    kb = InlineKeyboardBuilder()
    for label, app in obj_buttons:
        kb.button(text=label, web_app=app)
    for label, cb_str in matches[:8]:
        kb.button(text=label, callback_data=cb_str)
    kb.adjust(1)

    text = f"🔍 <b>Результаты по «{html.escape(raw_query)}»</b>"
    if groups:
        text += "\n" + text_objs
    if matches:
        text += "\n\n<b>Разделы</b> — кнопки ниже." if groups else ""
    await message.answer(text, parse_mode="HTML", reply_markup=kb.as_markup())



def _app_entry_url(value: str) -> str:
    """Use the configured HTTPS app path, never its query or fragment."""
    from urllib.parse import urlsplit, urlunsplit
    from bot.handlers.botmother_menu import _valid_mini_app_url

    raw = value.strip()
    if any(c.isspace() or c == "\\" for c in raw):
        return ""
    try:
        parts = urlsplit(raw)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            return ""
        parts.port  # validates malformed netloc ports
        if parts.hostname.lower().rstrip(".") in {"railway.app", "www.railway.app"}:
            return ""
        return _valid_mini_app_url(urlunsplit(parts._replace(query="", fragment="")))
    except ValueError:
        return ""


async def _open_shared_app_section(message: Message, card) -> None:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    from config import MINI_APP_URL

    url = _app_entry_url(MINI_APP_URL)
    if not url:
        await cmd_app(message)
        return
    from services.channel_editorial import POSTS

    editorial = POSTS.get(card.key)
    button = InlineKeyboardButton(text=editorial.cta if editorial else card.main_label,
                                  web_app=WebAppInfo(url=f"{url}#{card.route}"),
                                  style="primary" if editorial else None)
    await message.answer(f"<b>{html.escape(card.title)}</b>\n\n{html.escape(card.summary)}",
                         parse_mode="HTML",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button]]))


@router.message(Command("app"))
async def cmd_app(message: Message, prefer_workcenter: bool = False) -> None:
    """Открыть Infragram Mini App."""
    from config import MINI_APP_URL as _MINI_APP_URL
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from aiogram.types import WebAppInfo

    url = _app_entry_url(_MINI_APP_URL)

    if not url:
        # Инструкция по Railway — только администратору: клиенту она ничего не
        # даёт и читается как «сервис сломан».
        from bot.handlers.admin import is_admin
        if not is_admin(message.from_user.id):
            await message.answer(
                "📱 <b>Приложение временно недоступно</b>\n\n"
                "Все разделы есть и в боте: /menu",
                parse_mode="HTML",
            )
            return
        await message.answer(
            "📱 <b>Infragram Mini App</b>\n\n"
            "Приложение не настроено. Добавьте в Railway:\n"
            "<code>MINI_APP_URL = https://ВАШ-СЕРВИС.up.railway.app</code>\n\n"
            "1. Railway → ваш сервис → Settings → Networking → Generate Domain\n"
            "2. Скопируйте URL (например <code>abc123.up.railway.app</code>)\n"
            "3. Добавьте переменную: <code>MINI_APP_URL=https://abc123.up.railway.app</code>\n"
            "4. Перезапустите деплой",
            parse_mode="HTML",
        )
        return

    kb = InlineKeyboardBuilder()
    if prefer_workcenter:
        kb.button(text="🎛 Рабочий центр", web_app=WebAppInfo(url=f"{url}#workcenter"))
    kb.button(text="🌐 Открыть приложение", web_app=WebAppInfo(url=url))
    if not prefer_workcenter:
        kb.button(text="🎛 Рабочий центр", web_app=WebAppInfo(url=f"{url}#workcenter"))
    kb.adjust(1)
    await message.answer(
        "📱 <b>Infragram Mini App</b>\n\n"
        "Откройте приложение кнопкой ниже. Если Telegram X не поддерживает "
        "мини-приложения, отправьте /browser для входа в браузере. Вход подтверждается "
        "одноразовым кодом из этого бота.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(Command("pair", "browser", "svyaz", "svyazat"))
async def cmd_pair(message: Message, pool) -> None:
    """Выдать одноразовый код для входа в приложение на телефоне (вне Telegram).

    Приложение (PWA/APK) не может войти через Telegram, поэтому связываем его
    так: здесь берём код и вводим его в приложении один раз. Дальше приложение
    входит само.
    """
    if message.chat.type != "private":
        await message.answer("Для получения кода отправьте /pair в личном чате с ботом.")
        return
    await send_browser_login(message, pool, message.from_user.id)


async def send_browser_login(message: Message, pool, owner_id: int) -> None:
    """Одноразовый вход: секрет только в личном сообщении, не в URL."""
    from services import device_pairing
    from services.device_pairing import CODE_TTL_SEC, DEVICE_TTL_DAYS
    if message.chat.type != "private":
        await message.answer("Для входа отправьте /pair в личном чате с ботом.")
        return
    from config import MINI_APP_URL
    from bot.handlers.botmother_menu import _valid_mini_app_url
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    url = _valid_mini_app_url(MINI_APP_URL)
    if not url:
        await message.answer("Приложение пока недоступно. Все разделы есть в /menu.")
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="🌐 Открыть в браузере", url=url)
    kb.adjust(1)
    try:
        code = await device_pairing.create_pairing_code(pool, owner_id)
    except Exception:
        await message.answer(
            "⚠️ Не удалось создать код связывания. Попробуйте позже.", reply_markup=terminal_kb())
        return
    await message.answer(
        "🔗 <b>Код для входа в приложение</b>\n\n"
        f"<code>{code}</code>\n\n"
        f"Введите этот код в приложении на телефоне в течение "
        f"{CODE_TTL_SEC // 60} минут. После связывания приложение будет входить "
        f"само примерно {DEVICE_TTL_DAYS} дней — код больше не понадобится.\n\n"
        "Код одноразовый. Никому его не передавайте: тот, кто введёт код, "
        "получит доступ к вашей панели.",
        parse_mode="HTML", reply_markup=kb.as_markup(),
    )
