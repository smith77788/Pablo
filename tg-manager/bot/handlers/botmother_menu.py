"""Infragram — главное меню бота: пульт по шести разделам-задачам.

Бот — пульт: итоги, уведомления, статусы, быстрые действия и двери в
мини-апп. Полный интерфейс — мини-апп. Разделы главного меню берутся из одной
карты `services/task_sections.py`, той же, по которой собран экран «Разделы»
мини-аппа, — чтобы одну функцию не искали в двух разных местах.

Прежнее меню из восьми разделов по устройству системы («Активы & Сети»,
«Мониторинг & Защита» …) не удалено: оно живёт за кнопкой «🧰 Все
инструменты бота» (`BmCb(action="tools")`), и все его подразделы работают как
раньше.
"""

from __future__ import annotations
from services.security import safe_csv_writer  # выгрузка без формул

import asyncio
import html
import logging
from datetime import datetime, timezone

import asyncpg
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bot.utils.op_names import op_name, status_label
from bot.utils.picker_cap import cap_slice as _cap, cap_note_button as _cap_note

import os as _os
from aiogram.types import WebAppInfo as _WebAppInfo
from config import MINI_APP_URL as _MINI_APP_URL
from bot.utils.owner_error import owner_error

def _valid_mini_app_url(url: str) -> str:
    """Validate and normalise Mini App URL.
    - Rejects non-HTTPS or the railway.app marketing site.
    - Auto-appends /miniapp/ if user set just the root domain.
    - Normalises /miniapp → /miniapp/ (adds trailing slash).
    """
    u = url.strip()
    if not u or not u.startswith("https://"):
        return ""
    host = u.split("//", 1)[-1].split("/")[0]
    if host in ("railway.app", "www.railway.app"):
        return ""  # user accidentally copied the marketing site URL
    base = u.rstrip("/")   # remove trailing slashes
    after_scheme = base.split("//", 1)[-1]  # e.g. "abc.railway.app/miniapp"
    if "/" not in after_scheme:
        # Just a domain with no path at all → add /miniapp/
        return base + "/miniapp/"
    path = after_scheme.split("/", 1)[1]  # e.g. "miniapp" or "miniapp/index.html"
    if path == "miniapp" or path == "":
        return base.removesuffix("/miniapp") + "/miniapp/"
    # Already has a meaningful custom path — return as-is
    return u

_APP_URL = _valid_mini_app_url(_MINI_APP_URL)

from bot.callbacks import (
    NOTIFY_SETTINGS_ORIGIN,
    AccCb,
    AdIntelCb,
    AiCb,
    AssetTplCb,
    BmCb,
    BotCb,
    VaultCb,
    ChanCb,
    ChanFactCb,
    CleanerCb,
    ClustMCb,
    CommandsCb,
    CompCb,
    ContentMeshCb,
    DnaCb,
    ErrorReportCb,
    FunnelCb,
    GeoPresenceCb,
    GhostCb,
    GroupFCb,

    HealthCb,
    InfraCb,
    IntentCb,
    MassOpCb,
    MassPubCb,
    MemCb,
    NetBcCb,
    NetworkCb,
    OsintCb,
    NarrCb,
    ParserCb,
    KwCb,
    GuardCb,
    PersonaCb,
    PromoCb,
    ProxyCb,
    QuickPostCb,
    RankCb,
    RefCb,
    RelayCb,
    RegCb,
    ScheduleCb,
    SelfPromoCb,
    ShieldCb,
    StarsCb,
    SubCb,
    AutoReplyCb,
    DmCb,
    SpinCb,
    StrikeCb,
    HostCb,
    TopoCb,
    VisCb,
    WarmupCb,
    WorkspaceCb,
    EcoCb,
    GraphCb,
    ApiHubCb,
    ComplianceCb,
    NodesCb,
    BoostCb,
    InviterCb,
    ProfileSetterCb,
    PhoneCheckerCb,
    ReporterCb,
    ContentClonerCb,
    AutoRegCb,
    GrowthCb,
)
from bot.states import OpPlannerFSM
from bot.utils.subscription import require_plan, locked_text
from bot.utils.event_status import mark_handled_error
from bot.keyboards import subscription_locked_markup
from database import db
from services.logger import log_exc_swallow
from services import operation_bus
# Иконки и подписи статусов операции — один источник правды.
from services import op_status as _ost
from services.bg_tasks import spawn  # strong-ссылка для fire-and-forget (класс #14)
from bot.utils.op_helpers import safe_answer, terminal_kb

log = logging.getLogger(__name__)

from bot.utils.fmt import num_ru, plural  # noqa: E402

router = Router()


from bot.utils.op_names import op_name as _op_name  # noqa: E402
from bot.utils.op_helpers import no_bots_kb
from bot.utils.op_helpers import cancel_kb

def _lock(user_plan: str, required: str) -> str:
    from bot.utils.subscription import PLAN_LEVELS, coerce_plan

    if PLAN_LEVELS.get(coerce_plan(user_plan), 0) < PLAN_LEVELS.get(
        coerce_plan(required), 0
    ):
        return "🔒 "
    return ""


async def _get_user_plan(pool: asyncpg.Pool, user_id: int) -> str:
    from bot.utils.subscription import get_plan

    try:
        return await get_plan(pool, user_id)
    except Exception:
        return "free"


async def _fire_cross_nav(
    pool: asyncpg.Pool,
    owner_id: int,
    from_type: str,
    from_id: int,
    to_type: str,
    to_id: int,
) -> None:
    """Non-blocking cross-navigation event — call with asyncio.create_task."""
    try:
        from services import behavioral_engine

        await behavioral_engine.record_cross_nav(
            pool, owner_id, from_type, from_id, to_type, to_id
        )
    except Exception:
        log_exc_swallow(log, "Не удалось записать событие cross-navigation")


# ── Keyboard builders ─────────────────────────────────────────────────────


def _format_progress_bar(done: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "-" * width
    pct = max(0.0, min(1.0, done / total))
    filled = min(width, round(width * pct))
    return "#" * filled + "-" * (width - filled)


def _app_button(kb, text: str, screen: str = "") -> bool:
    """Кнопка-дверь в мини-апп (раздел — через #<kind>, см. runPulseAction)."""
    if not _APP_URL:
        return False
    url = f"{_APP_URL}#{screen}" if screen else _APP_URL
    kb.button(text=text, web_app=_WebAppInfo(url=url))
    return True


def _main_menu_kb(live: dict | None = None):
    """Главное меню: Итоги, шесть разделов по задачам, уведомления и двери.

    Порядок и названия разделов — из `services.task_sections.CORE`.

    `live` — то, что происходит прямо сейчас: идущие операции и свежие
    предупреждения по аккаунтам. Раньше главный экран называл их только
    числом в строке статистики («🔔 3 алертов»), и чтобы их увидеть, надо
    было знать, что они лежат в «Все инструменты → Мониторинг». Теперь,
    пока они есть, они — первые кнопки экрана.
    """
    from services.task_sections import CORE

    kb = InlineKeyboardBuilder()
    rows: list[int] = []
    live = live or {}
    running = int(live.get("running") or 0)
    alerts = int(live.get("alerts") or 0)
    if running:
        kb.button(text=f"⏳ Идут операции: {running}", callback_data=BmCb(action="ops"))
        rows.append(1)
    if alerts:
        kb.button(text=f"🔔 Предупреждения за сутки: {alerts}", callback_data=BmCb(action="alerts"))
        rows.append(1)
    if _app_button(kb, "🌐 Открыть приложение"):
        rows.append(1)
    kb.button(text="📊 Итоги за неделю", callback_data=BmCb(action="summary"))
    rows.append(1)
    kb.button(text="🗄 Хранилище диалогов", callback_data=VaultCb(a="how"))
    rows.append(1)
    kb.button(text="📡 Канал новых пользователей", callback_data=BmCb(action="notify_destinations"))
    rows.append(1)
    secs = [s for s in CORE if s.key != "overview"]
    for sec in secs:
        kb.button(text=f"{sec.emoji} {sec.title}", callback_data=BmCb(action="section", sub=sec.key))
    rows += [2] * (len(secs) // 2) + ([1] if len(secs) % 2 else [])
    kb.button(text="🎯 Умные цели (ИИ-помощник)", callback_data=IntentCb(action="menu"))
    kb.button(text="🔔 Уведомления", callback_data=BmCb(action="notifications"))
    kb.button(text="🧰 Все инструменты бота", callback_data=BmCb(action="tools"))
    kb.button(text="⚙️ Настройки", callback_data=BmCb(action="settings"))
    rows += [1, 2, 1]
    kb.adjust(*rows)
    return kb.as_markup()


def _tools_kb():
    """Прежнее меню из восьми разделов — за кнопкой «Все инструменты бота»."""
    kb = InlineKeyboardBuilder()
    kb.button(text="🏗 Активы & Сети", callback_data=BmCb(action="assets"))
    kb.button(text="⚡ Операции", callback_data=BmCb(action="operations"))
    kb.button(text="📢 Рассылки & Связь", callback_data=BmCb(action="comms"))
    kb.button(text="📊 Аналитика", callback_data=BmCb(action="analytics"))
    kb.button(text="🛡️ Мониторинг & Защита", callback_data=BmCb(action="monitoring"))
    kb.button(text="🚀 Рост & Продвижение", callback_data=BmCb(action="growth"))
    kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    kb.adjust(2, 2, 2, 1)
    return kb.as_markup()


def _section_buttons(key: str, plan: str = "free") -> list[tuple[str, object]]:
    """Быстрые действия раздела в самом боте — то, что удобно сделать с телефона.

    Остальное — в мини-аппе: кнопка «Открыть раздел в приложении» ведёт ровно
    туда же, куда плитка раздела на главном экране приложения.
    """
    from bot.callbacks import ContactsHubCb, TaskCb

    if key == "audience":
        return [
            ("👥 Парсер аудитории", ParserCb(action="menu")),
            ("🎯 Перехватчик лидов", KwCb(action="menu")),
            ("📨 Инвайтер", InviterCb(action="menu")),
            ("📇 Контакты", ContactsHubCb(action="menu")),
            ("🧬 ДНК аудитории", DnaCb(action="menu")),
            ("🕵️ Поиск по нику", OsintCb(action="menu")),
        ]
    if key == "messages":
        return [
            ("📸 Инстаграм · Общение и CRM", BmCb(action="instagram")),
            ("📢 Рассылка через бота", BotCb(action="list", page=0)),
            ("🌐 Рассылка по сети ботов", NetBcCb(action="choose_target")),
            ("📨 Личные сообщения", DmCb(action="menu")),
            ("📅 Расписание", BmCb(action="schedules")),
            ("🤖 Авто-ответы", BmCb(action="pick_bot_for", sub="ar")),
            ("🔗 Воронки", BmCb(action="pick_bot_for", sub="fn")),
            (f"{_lock(plan, 'starter')}📤 Публикация в каналы", MassPubCb(action="menu")),
        ]
    if key == "channels":
        return [
            ("🤖 Мои боты", BotCb(action="list", page=0)),
            ("📡 Каналы", ChanCb(action="menu")),
            ("👥 Группы", GroupFCb(action="menu")),
            ("🏭 Фабрика каналов", ChanFactCb(action="menu")),
            ("🚀 Продвижение ботов", PromoCb(action="menu")),
            ("🚀 Накрутка", BoostCb(action="menu")),
            (f"{_lock(plan, 'enterprise')}⚔️ Массовые жалобы", StrikeCb(action="menu")),
        ]
    if key == "sales":
        return [
            ("💬 Ответы оператора", BmCb(action="pick_bot_for", sub="relay")),
            ("📇 Контакты и сделки", ContactsHubCb(action="menu")),
            ("⭐ Звёзды", StarsCb(action="menu")),
            ("👥 Рефералы", RefCb(action="menu")),
        ]
    if key == "accounts":
        return [
            ("📱 TG-аккаунты", AccCb(action="menu")),
            ("💓 Пульс флота", BotCb(action="pulse")),
            ("❤️ Здоровье", HealthCb(action="menu")),
            ("🔥 Прогрев", WarmupCb(action="menu")),
            ("🌐 Прокси", ProxyCb(action="menu")),
            ("🛡️ Защита аккаунтов", ShieldCb(action="menu")),
            ("💸 Экономика флота", BotCb(action="budget")),
            ("⚡ Активные задачи", TaskCb(action="list")),
        ]
    return []


def _section_kb(key: str, plan: str = "free", live_buttons: list | None = None):
    """`live_buttons` — то, что требует внимания прямо сейчас (аккаунты без
    сессии, пустой флот): они идут первыми, над обычными действиями раздела."""
    kb = InlineKeyboardBuilder()
    rows: list[int] = []
    for text, cb in live_buttons or []:
        kb.button(text=text, callback_data=cb)
        rows.append(1)
    if _app_button(kb, "🌐 Открыть раздел в приложении", f"section:{key}"):
        rows.append(1)
    btns = _section_buttons(key, plan)
    for text, cb in btns:
        kb.button(text=text, callback_data=cb)
    rows += [2] * (len(btns) // 2) + ([1] if len(btns) % 2 else [])
    kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    rows.append(1)
    kb.adjust(*rows)
    return kb.as_markup()


def _assets_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="📱 TG-аккаунты", callback_data=AccCb(action="menu"))
    kb.button(text="🤖 Мои боты", callback_data=BotCb(action="list", page=0))
    kb.button(text="📡 Каналы", callback_data=ChanCb(action="menu"))
    kb.button(text="👥 Группы", callback_data=GroupFCb(action="menu"))
    kb.button(text="🏭 Фабрика каналов", callback_data=ChanFactCb(action="menu"))
    kb.button(text="🔗 Кластеры акк.", callback_data=ClustMCb(action="menu"))
    kb.button(text="🌐 Экосистемы сетей", callback_data=EcoCb(action="menu"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="main"))
    kb.adjust(2, 2, 2, 1, 1)
    return kb.as_markup()


def _operations_kb(plan: str = "free"):
    from bot.callbacks import PackCb

    kb = InlineKeyboardBuilder()
    kb.button(text=f"{_lock(plan,'enterprise')}⚔️ Массовые жалобы", callback_data=StrikeCb(action="menu"))
    kb.button(text="🖥️ Аренда сервера", callback_data=HostCb(action="menu"))
    kb.button(text=f"{_lock(plan,'enterprise')}🌍 Гео-сеть: создать", callback_data=GeoPresenceCb(action="menu"))
    kb.button(text=f"{_lock(plan,'starter')}📤 Публикация", callback_data=MassPubCb(action="menu"))
    kb.button(text=f"{_lock(plan,'starter')}✍️ Быстрый пост", callback_data=QuickPostCb(action="start"))
    kb.button(text="🚀 Накрутка", callback_data=BoostCb(action="menu"))
    kb.button(text="👥 Инвайтер", callback_data=InviterCb(action="menu"))
    kb.button(text="📋 Контент-клонер", callback_data=ContentClonerCb(action="menu"))
    kb.button(text="⚡ Массовые действия", callback_data=BmCb(action="bulk_ops"))
    kb.button(text=f"{_lock(plan,'starter')}🔗 Связки (бот+каналы)", callback_data=PackCb(action="menu"))
    kb.button(text="🎁 Подарки", callback_data="gt:main")
    kb.button(text="📋 Очередь задач", callback_data=MassOpCb(action="queue"))
    kb.button(text=f"{_lock(plan,'starter')}⏱️ Планировщик", callback_data=BmCb(action="op_planner"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="main"))
    kb.adjust(2, 2, 2, 2, 2, 2, 2, 1, 1)
    return kb.as_markup()


def _comms_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="📸 Инстаграм · Общение и CRM", callback_data=BmCb(action="instagram"))
    kb.button(text="📢 Рассылка через бота", callback_data=BotCb(action="list", page=0))
    kb.button(text="🌐 Рассылка по сети", callback_data=NetBcCb(action="choose_target"))
    kb.button(text="📨 Личные сообщения (DM)", callback_data=DmCb(action="menu"))
    kb.button(text="📅 Расписание рассылок", callback_data=BmCb(action="schedules"))
    kb.button(text="💬 Ответы оператора", callback_data=BmCb(action="pick_bot_for", sub="relay"))
    kb.button(text="🤖 Авто-ответы бота", callback_data=BmCb(action="pick_bot_for", sub="ar"))
    kb.button(text="🔗 Воронки (цепочки)", callback_data=BmCb(action="pick_bot_for", sub="fn"))
    kb.button(text="🎲 Spintax (рандомизация)", callback_data=SpinCb(action="menu"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="main"))
    kb.adjust(1, 2, 2, 2, 2, 1)
    return kb.as_markup()


def _analytics_kb(plan: str = "free"):
    kb = InlineKeyboardBuilder()
    kb.button(text="📈 Дашборд метрик", callback_data=BmCb(action="metrics_dashboard"))
    kb.button(text="🔎 Ключевые слова", callback_data=BmCb(action="pick_bot_for", sub="rank"))
    kb.button(text="📊 Позиции в поиске", callback_data=VisCb(action="dashboard"))
    kb.button(text="🏆 Конкуренты", callback_data=CompCb(action="menu"))
    kb.button(text="📈 SEO-аудит", callback_data=ChanFactCb(action="seo_pick"))
    kb.button(text="🎯 Разведка рекламы", callback_data=AdIntelCb(action="menu"))
    kb.button(text="🧬 ДНК аудитории", callback_data=DnaCb(action="menu"))
    kb.button(text="🕸️ Граф связей", callback_data=TopoCb(action="menu"))
    kb.button(text="🌐 Граф аудитории", callback_data=GraphCb(action="menu"))
    kb.button(text="📅 Анализ регистраций", callback_data=RegCb(action="analyze_start"))
    kb.button(text=f"{_lock(plan,'enterprise')}🧠 Поведение пользов.", callback_data=BmCb(action="behavioral"))
    kb.button(text="🔔 Алерты", callback_data=BmCb(action="alerts"))
    kb.button(text=f"{_lock(plan,'starter')}📋 Отчёты", callback_data=BmCb(action="vis_reports"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="main"))
    kb.adjust(2, 2, 2, 2, 2, 2, 1)
    return kb.as_markup()


def _monitoring_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="❤️ Здоровье акк.", callback_data=HealthCb(action="menu"))
    kb.button(text="🔥 Прогрев акк.", callback_data=WarmupCb(action="menu"))
    kb.button(text="👥 Парсер аудитории", callback_data=ParserCb(action="menu"))
    kb.button(text="🎯 Перехватчик лидов", callback_data=KwCb(action="menu"))
    kb.button(text="🛡 Модератор чатов", callback_data=GuardCb(action="menu"))
    kb.button(text="🧹 Очиститель акк.", callback_data=CleanerCb(action="menu"))
    kb.button(text="🎨 Сеттер профилей", callback_data=ProfileSetterCb(action="menu"))
    kb.button(text="📱 Чекер номеров", callback_data=PhoneCheckerCb(action="menu"))
    kb.button(text="🚨 Репортер", callback_data=ReporterCb(action="menu"))
    kb.button(text="🌐 Прокси", callback_data=ProxyCb(action="menu"))
    kb.button(text="📊 Инфра-аналитика", callback_data=InfraCb(action="menu"))
    kb.button(text="👻 Призрак", callback_data=GhostCb(action="menu"))
    # «Физика» (риск бана по аккаунтам) — раздел «Защиты аккаунтов», как в мини-аппе.
    kb.button(text="🛡️ Защита аккаунтов", callback_data=ShieldCb(action="menu"))
    kb.button(text="📡 Ноды (форум-пространство)", callback_data=NodesCb(action="menu"))
    kb.button(text="🤖 Авторег (SMS API)", callback_data=AutoRegCb(action="menu"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="main"))
    kb.adjust(2, 2, 2, 2, 2, 2, 2, 1, 1)
    return kb.as_markup()


def _settings_kb(plan: str = "free"):
    kb = InlineKeyboardBuilder()
    kb.button(text="💳 Подписка & Тариф", callback_data=SubCb(action="menu"))
    kb.button(text="👥 Рефералы", callback_data=RefCb(action="menu"))
    kb.button(text=f"{_lock(plan,'enterprise')}🤖 ИИ-ассистент", callback_data=AiCb(action="start"))
    kb.button(text="🔔 Уведомления", callback_data=BmCb(action="notifications", page=NOTIFY_SETTINGS_ORIGIN))
    kb.button(text="🤖 Команды бота", callback_data=BmCb(action="pick_bot_for", sub="cmd"))
    kb.button(text=f"{_lock(plan,'starter')}📄 Шаблоны", callback_data=AssetTplCb(action="menu"))
    kb.button(text=f"{_lock(plan,'enterprise')}🏢 Пространства", callback_data=WorkspaceCb(action="menu"))
    kb.button(text="🔑 API доступ", callback_data=ApiHubCb(action="menu"))
    kb.button(text="🎭 Персоны", callback_data=PersonaCb(action="menu"))
    kb.button(text="🧠 ИИ Память", callback_data=MemCb(action="menu", bot_id=0))
    kb.button(text="🐛 Сообщить об ошибке", callback_data=ErrorReportCb(action="start"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="main"))
    kb.adjust(2, 2, 2, 2, 2, 2, 1)
    return kb.as_markup()


def _growth_kb(plan: str = "free"):
    from bot.callbacks import CloneAdaptCb, AutoFunnelCb

    kb = InlineKeyboardBuilder()
    kb.button(text="🚀 Продвижение ботов", callback_data=PromoCb(action="menu"))
    kb.button(text="⭐ Звёзды", callback_data=StarsCb(action="menu"))
    kb.button(text="🕸️ Сеть контента", callback_data=ContentMeshCb(action="menu"))
    kb.button(text="⚡ Авто-воронки", callback_data=AutoFunnelCb(action="menu"))
    kb.button(text="📖 Нарратив", callback_data=NarrCb(action="menu"))
    kb.button(text="🔀 Клон и адаптация", callback_data=CloneAdaptCb(action="menu"))
    kb.button(text="🌱 Агент роста", callback_data=GrowthCb(action="menu"))
    kb.button(text="📣 Самопиар", callback_data=SelfPromoCb(action="menu"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="main"))
    kb.adjust(2, 2, 2, 2, 1)
    return kb.as_markup()


# keep old function as alias so back-buttons from other handlers still work
def _infrastructure_kb():
    return _assets_kb()


def _broadcasts_kb():
    return _comms_kb()


def _visibility_kb():
    return _analytics_kb()


def _bulk_ops_kb(plan: str = "free"):
    kb = InlineKeyboardBuilder()
    kb.button(text=f"{_lock(plan,'pro')}🤖 Боты (массово)", callback_data=NetworkCb(action="menu"))
    kb.button(
        text=f"{_lock(plan,'starter')}📡 Каналы: вступить и выйти массово", callback_data=ChanCb(action="bulk_menu")
    )
    kb.button(text=f"{_lock(plan,'starter')}📤 Публикация в каналы", callback_data=MassPubCb(action="menu"))
    kb.button(text="📱 Аккаунты (массово)", callback_data=MassOpCb(action="menu"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="operations"))
    kb.adjust(2, 2, 1)
    return kb.as_markup()


def _wip_kb(back_action: str = "main"):
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад к меню", callback_data=BmCb(action=back_action))
    kb.adjust(1)
    return kb.as_markup()


# Сколько главное меню ждёт строку статистики, прежде чем показаться без неё.
_MAIN_STATS_WAIT = 0.8
# Ссылки на недождавшиеся подсчёты, чтобы сборщик мусора не снял их на полпути.
_MAIN_STATS_INFLIGHT: set = set()

_MAIN_MENU_TEXT = (
    "🏠 <b>Infragram</b>\n\n"
    "📊 <b>Итоги</b> — деньги, лиды, ответы и охват за неделю\n"
    "👥 <b>Аудитория</b> — собрать людей, база контактов, инвайт\n"
    "✉️ <b>Сообщения</b> — рассылки, публикации, воронки\n"
    "📡 <b>Каналы и боты</b> — создать, оформить, продвинуть\n"
    "💰 <b>Продажи</b> — клиенты, сделки, оплаты\n"
    "📱 <b>Аккаунты</b> — аккаунты, прокси, прогрев, защита\n\n"
    "<i>Полный интерфейс — в приложении. Прежнее меню по модулям — "
    "«🧰 Все инструменты бота».</i>"
)

_TOOLS_MENU_TEXT = (
    "🧰 <b>Все инструменты бота</b>\n\n"
    "Прежнее меню по модулям: всё, что умеет бот, разложено по устройству "
    "системы.\n\n"
    "🏗 <b>Активы и сети</b> — аккаунты, боты, каналы, группы, кластеры\n"
    "⚡ <b>Операции</b> — жалобы, присутствие, публикация, массовые действия\n"
    "📢 <b>Рассылки и связь</b> — рассылки, личные сообщения, авто-ответы\n"
    "📊 <b>Аналитика</b> — позиции, SEO, конкуренты, поведение аудитории\n"
    "🛡️ <b>Мониторинг и защита</b> — прогрев, прокси, Призрак, защита аккаунтов\n"
    "🚀 <b>Рост и продвижение</b> — продвижение, Агент роста, Звёзды, сети контента"
)

# ── /menu command ─────────────────────────────────────────────────────────


@router.message(Command("menu"))
async def cmd_menu(message: Message) -> None:
    await send_main_menu(message)


async def send_main_menu(message: Message, extra: str = "") -> None:
    """Единый экран для /start и /menu во всех клиентах."""
    await message.answer(
        _MAIN_MENU_TEXT + ("\n\n" + extra if extra else ""),
        parse_mode="HTML",
        reply_markup=_main_menu_kb(),
    )


@router.callback_query(BmCb.filter(F.action == "browser_login"))
async def cb_browser_login(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    from bot.handlers.start import send_browser_login
    if not callback.message or callback.message.chat.type != "private":
        await safe_answer(callback,
            "Для входа через браузер отправьте /pair в личном чате с ботом.", show_alert=True)
        return
    await safe_answer(callback)
    await send_browser_login(callback.message, pool, callback.from_user.id)


# ── Helpers ───────────────────────────────────────────────────────────────


async def _edit(callback: CallbackQuery, text: str, markup=None) -> None:
    """Edit existing message or send new one only if message is truly gone."""
    try:
        if callback.message:
            await callback.message.edit_text(
                text, parse_mode="HTML", reply_markup=markup
            )
        else:
            await callback.bot.send_message(
                callback.from_user.id, text, parse_mode="HTML", reply_markup=markup
            )
    except Exception as e:
        err_str = str(e).lower()
        if "message is not modified" in err_str:
            return
        if "there is no text in the message to edit" in err_str:
            try:
                await callback.message.edit_caption(
                    caption=text, parse_mode="HTML", reply_markup=markup
                )
                return
            except Exception as e:
                log.warning("_edit edit_caption fallback: %s", e)
        if (
            "message to edit not found" in err_str
            or "message can't be edited" in err_str
        ):
            try:
                await callback.bot.send_message(
                    callback.from_user.id, text, parse_mode="HTML", reply_markup=markup
                )
            except Exception:
                log_exc_swallow(
                    log, "Не удалось отправить fallback-сообщение при ошибке _edit"
                )
        else:
            log.warning("BotMother _edit error (no fallback): %s", e)


# ── Main menu callback ────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "main"))
async def cb_main(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool, state: FSMContext
) -> None:
    from bot.utils import menu_cache
    await safe_answer(callback)
    # Главное меню — корень: возврат сюда завершает любой мастер. Без очистки
    # пользователь, вышедший из середины ввода, оставался в FSM-состоянии, и
    # следующее его сообщение уходило в брошенный шаг — бот отвечал про поле,
    # которое человек уже покинул.
    try:
        if await state.get_state() is not None:
            await state.clear()
    except Exception:
        log.debug("cb_main: очистка состояния не удалась", exc_info=True)
    user_id = callback.from_user.id

    # Check 30-second cache — serve instantly on repeat visits
    cache_key = f"u:{user_id}:main_stats"
    live_key = f"u:{user_id}:main_live"
    cached = menu_cache.get(cache_key, ttl=30.0)
    if cached is not None:
        await _edit(callback, _MAIN_MENU_TEXT + cached,
                    _main_menu_kb(menu_cache.get(live_key, ttl=30.0)))
        return

    # Одна правка экрана, а не две. Раньше меню выводилось сразу, а строка
    # статистики дописывалась вторым edit из фоновой задачи. Если человек успевал
    # нажать следующую кнопку (например «Подключить бота»), запоздавшая правка
    # затирала уже открытый экран главным меню — экран «мигал» и шаг терялся.
    # Теперь ждём статистику недолго; не успела — меню без неё, а подсчёт
    # доезжает в кэш и покажется при следующем открытии.
    async def _stats_line() -> str:
        status_line = ""
        try:
            from services import infra_pressure as _ip

            row, pdata = await asyncio.gather(
                pool.fetchrow(_main_stats_sql(), user_id),
                _ip.compute_pressure(pool, user_id),
                return_exceptions=True,
            )
            if isinstance(row, BaseException):
                row = None
            if isinstance(pdata, BaseException):
                pdata = {}
            if row:
                today_ops = row["today_ops"] or 0
                active_accs = row["active_accs"] or 0
                in_cooldown = row["in_cooldown"] or 0
                new_alerts = row["new_alerts"] or 0
                p_score = pdata.get("score", 0) if isinstance(pdata, dict) else 0
                p_emoji = pdata.get("level_emoji", "🟢") if isinstance(pdata, dict) else "🟢"
                pressure_str = f" · Риск бана: {p_emoji} {p_score}" if p_score else ""
                alert_str = (
                    f" · 🔔 {new_alerts} "
                    f"{plural(new_alerts, 'предупреждение', 'предупреждения', 'предупреждений')}"
                    if new_alerts else ""
                )
                cooldown_str = f" · ⏳ {in_cooldown} на паузе" if in_cooldown else ""
                status_line = (
                    f"\n\n<i>📈 Сегодня: {today_ops} {plural(today_ops, 'операция', 'операции', 'операций')}"
                    f" · {active_accs} {plural(active_accs, 'аккаунт готов', 'аккаунта готовы', 'аккаунтов готовы')}"
                    f"{pressure_str}{cooldown_str}{alert_str}</i>"
                )
                try:
                    running_ops = int(row["running_ops"] or 0)
                except (KeyError, TypeError, ValueError):
                    running_ops = 0
                menu_cache.set(live_key, {"running": running_ops, "alerts": new_alerts})
        except Exception:
            log_exc_swallow(log, "cb_main: stats fetch failed")
        menu_cache.set(cache_key, status_line)
        return status_line

    task = asyncio.ensure_future(_stats_line())
    done, _pending = await asyncio.wait({task}, timeout=_MAIN_STATS_WAIT)
    line = task.result() if task in done else ""
    if task not in done:
        _MAIN_STATS_INFLIGHT.add(task)
        task.add_done_callback(_MAIN_STATS_INFLIGHT.discard)
    live = menu_cache.get(live_key, ttl=30.0) if task in done else None
    await _edit(callback, _MAIN_MENU_TEXT + line, _main_menu_kb(live))


# ── Итоги, разделы по задачам, все инструменты ─────────────────────────────


@router.callback_query(BmCb.filter(F.action == "summary"))
async def cb_summary(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Итоги за неделю» прямо в боте — тот же расчёт, что на главном экране
    мини-аппа (`services/results_summary.py`): деньги, лиды, ответы, охват и
    до трёх карточек «требует внимания». Кнопки ведут в приложение — бот
    здесь пульт, а работа с проблемой — в полном интерфейсе."""
    await safe_answer(callback)
    from services import results_summary as _rs

    try:
        summary = await asyncio.wait_for(_rs.compute(pool, callback.from_user.id, 7), 8)
        text = _rs.bot_text(summary)
    except Exception:
        log_exc_swallow(log, "cb_summary: итоги не посчитались")
        text = "📊 <b>Итоги за 7 дн.</b>\n\n⚠️ Сейчас не удалось посчитать — попробуйте через минуту."
    kb = InlineKeyboardBuilder()
    rows: list[int] = []
    if _app_button(kb, "🌐 Открыть итоги в приложении", "summary"):
        rows.append(1)
    kb.button(text="🔄 Обновить", callback_data=BmCb(action="summary"))
    kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    rows.append(2)
    kb.adjust(*rows)
    await _edit(callback, text, kb.as_markup())


@router.callback_query(BmCb.filter(F.action == "instagram"))
async def cb_instagram(callback: CallbackQuery) -> None:
    """Видимая дверь в Instagram из обычного меню бота."""
    await safe_answer(callback)
    text = (
        "📸 <b>Инстаграм в Infragram</b>\n\n"
        "• Личный аккаунт — контакты, этапы, теги, заметки и ручное общение в Instagram.\n"
        "• Профессиональный аккаунт — подключение через Meta, Direct и ответы в доступном окне переписки.\n"
        "• CRM — фильтры, сегменты, шаблоны и история работы с аудиторией.\n\n"
        "Откройте модуль кнопкой ниже. Для работы Direct нужны настроенные доступы Meta."
    )
    kb = InlineKeyboardBuilder()
    if not _app_button(kb, "📸 Открыть Инстаграм", "instagram"):
        text += "\n\nАдрес приложения пока не настроен. Обратитесь к администратору."
    kb.button(text="🌐 Войти через браузер", callback_data=BmCb(action="browser_login"))
    kb.button(text="← Сообщения", callback_data=BmCb(action="section", sub="messages"))
    kb.adjust(1)
    await _edit(callback, text, kb.as_markup())


@router.callback_query(BmCb.filter(F.action == "section"))
async def cb_section(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    """Раздел по задаче: что в нём делают, быстрые действия в боте и дверь
    в тот же раздел мини-аппа."""
    await safe_answer(callback)
    from services.task_sections import BY_KEY

    sec = BY_KEY.get(callback_data.sub or "")
    if sec is None:
        await _edit(callback, "⚠️ Такого раздела больше нет.", _main_menu_kb())
        return
    plan = await _get_user_plan(pool, callback.from_user.id)
    text = f"{sec.emoji} <b>{html.escape(sec.title)}</b>\n\n{html.escape(sec.desc)}"
    try:
        live_line, live_buttons = await asyncio.wait_for(
            _section_live(pool, callback.from_user.id, sec.key), _SECTION_LIVE_WAIT
        )
    except Exception:
        log_exc_swallow(log, "cb_section: состояние раздела не посчиталось")
        live_line, live_buttons = "", []
    text += live_line
    if _APP_URL:
        text += "\n\n<i>Все инструменты раздела — в приложении. Здесь — быстрые действия.</i>"
    await _edit(callback, text, _section_kb(sec.key, plan, live_buttons))


def _main_stats_sql() -> str:
    """Строка статистики главного меню — одним запросом ($1 = owner_id).

    Аккаунты и очередь — те же числа, что на главной приложения
    (services/owner_counts): подзапросы — ровно тексты общего счётчика.
    Раньше «N аккаунтов» здесь было `is_active` — вместе с забаненными и
    отозванными, а «сегодня операций» складывало ДЕЙСТВИЯ аккаунтов
    (operation_audit) с ОПЕРАЦИЯМИ очереди.
    """
    from services import owner_counts as _oc

    return f"""SELECT
        (SELECT COUNT(*) FROM operation_queue
          WHERE owner_id=$1 AND created_at >= CURRENT_DATE) AS today_ops,
        o.running + o.pending AS running_ops,
        f.ready AS active_accs,
        f.cooldown AS in_cooldown,
        (SELECT COUNT(*) FROM restriction_events
          WHERE owner_id=$1 AND created_at > now() - INTERVAL '24h') AS new_alerts
    FROM ({_oc.accounts_sql()}) f, ({_oc.operations_sql()}) o"""


_SECTION_LIVE_WAIT = 1.5


async def _section_live(pool: asyncpg.Pool, uid: int, key: str) -> tuple[str, list]:
    """Что в разделе происходит сейчас: строка-сводка и кнопки к проблемам.

    Раздел «Аккаунты» раньше был только описанием: что аккаунт вылетел из
    сессии или попал под ограничения, владелец узнавал, открыв список и
    пролистав его. Теперь число стоит на экране раздела, а кнопка ведёт
    ровно туда, где это чинится. Пустой флот — кнопка «добавить» первой.
    """
    if key == "accounts":
        # Те же числа, что на главной приложения (services/owner_counts).
        # Раньше «с ограничениями» считались по своему списку статусов, где
        # был несуществующий `restricted` и не было `frozen` и `deleted`.
        from services import owner_counts as _oc

        fleet = await _oc.accounts(pool, uid)
        row = {
            "total": fleet["total"],
            "paused": fleet["cooldown"],
            "limited": fleet["restricted"] + fleet["lost"],
            "expired": fleet["session_expired"],
        }
        total = int(row["total"] or 0) if row else 0
        if not total:
            return (
                "\n\n<i>Аккаунтов пока нет — без них не работают ни инвайт, "
                "ни рассылка в личку, ни публикация.</i>",
                [("➕ Добавить первый аккаунт", AccCb(action="add"))],
            )
        paused, limited, expired = (int(row[k] or 0) for k in ("paused", "limited", "expired"))
        parts = [f"{total} {plural(total, 'аккаунт', 'аккаунта', 'аккаунтов')}"]
        if paused:
            parts.append(f"⏳ {paused} на паузе")
        if limited:
            parts.append(f"⚠️ {limited} с ограничениями")
        if expired:
            parts.append(f"🔑 {expired} без сессии")
        buttons: list = []
        if expired:
            buttons.append((f"🔑 Войти заново: {expired}", AccCb(action="reauth_list")))
        if limited:
            buttons.append((f"⚠️ С ограничениями: {limited}", HealthCb(action="menu")))
        return "\n\n<i>Сейчас: " + " · ".join(parts) + "</i>", buttons
    if key == "channels":
        from services.mini_app_api import _BOTS_VISIBLE_SQL, _CHANNELS_VISIBLE_SQL

        row = await pool.fetchrow(
            # Видимость — та же, что у списков приложения: без удалённых
            # ботов, со своими, экосистемными и из рабочих пространств.
            f"""SELECT (SELECT COUNT(*) FROM managed_bots mb WHERE {_BOTS_VISIBLE_SQL}) AS bots,
                      (SELECT COUNT(*) FROM managed_channels WHERE {_CHANNELS_VISIBLE_SQL}) AS chans""",
            uid,
        )
        bots = int(row["bots"] or 0) if row else 0
        chans = int(row["chans"] or 0) if row else 0
        line = (
            f"\n\n<i>Сейчас: {bots} {plural(bots, 'бот', 'бота', 'ботов')}"
            f" · {chans} {plural(chans, 'канал', 'канала', 'каналов')}</i>"
        )
        buttons = [] if bots else [("➕ Подключить бота", BotCb(action="add"))]
        return line, buttons
    if key == "messages":
        return await _messages_live(pool, uid)
    if key == "audience":
        return await _audience_live(pool, uid)
    return "", []


async def _audience_live(pool: asyncpg.Pool, uid: int) -> tuple[str, list]:
    """Раздел «Аудитория»: сколько людей собрано, идёт ли сбор, и следующий шаг.

    Собранная база раньше лежала за «Парсер → История запусков», а от неё до
    инвайта — ещё один выбор той же базы из списка. Теперь последний удачный
    сбор — кнопка «📨 Пригласить собранных» прямо на экране раздела.
    """
    row = await pool.fetchrow(
        """WITH last AS (
               SELECT id, source_ref, total_saved FROM parser_runs
               WHERE owner_id=$1 AND status='done' AND total_saved > 0
               ORDER BY finished_at DESC NULLS LAST, id DESC LIMIT 1)
           SELECT (SELECT COUNT(DISTINCT tg_user_id) FROM parsed_audiences
                   WHERE owner_id=$1) AS people,
                  (SELECT COUNT(*) FROM parser_runs WHERE owner_id=$1
                   AND status IN ('pending','running')) AS running,
                  (SELECT id FROM last) AS last_run_id,
                  (SELECT source_ref FROM last) AS last_source,
                  (SELECT total_saved FROM last) AS last_saved""",
        uid,
    )
    people = int(row["people"] or 0) if row else 0
    running = int(row["running"] or 0) if row else 0
    buttons: list = []
    if running:
        buttons.append((f"🔄 Идёт сбор аудитории: {running}", ParserCb(action="runs")))
    if not people and not running:
        return (
            "\n\n<i>Базы пока нет — соберите участников канала или группы, "
            "и их можно будет пригласить или написать им.</i>",
            [("👥 Собрать первую аудиторию", ParserCb(action="menu"))],
        )
    last_id = row["last_run_id"] if row else None
    if last_id:
        src = str(row["last_source"] or "").strip()
        if src and not src.startswith("@") and not src.lstrip("-").isdigit():
            src = "@" + src
        if len(src) > 22:
            src = src[:21] + "…"
        saved = num_ru(int(row["last_saved"] or 0))
        label = f"📨 Пригласить собранных из {src}: {saved}" if src else f"📨 Пригласить собранных: {saved}"
        buttons.append((label, InviterCb(action="from_run", item=str(last_id))))
    parts = [f"{num_ru(people)} {plural(people, 'человек', 'человека', 'человек')} в базе"]
    if running:
        parts.append(f"🔄 {running} {plural(running, 'сбор', 'сбора', 'сборов')} идёт")
    return "\n\n<i>Сейчас: " + " · ".join(parts) + "</i>", buttons


async def _messages_live(pool: asyncpg.Pool, uid: int) -> tuple[str, list]:
    """Раздел «Сообщения»: какие рассылки и кампании в личку идут прямо сейчас.

    Раньше, чтобы увидеть ход рассылки, надо было знать путь «Мои боты → бот
    → Рассылка → История». Теперь идущая рассылка — кнопка с прогрессом на
    экране раздела, а кампания в личку на паузе — кнопка к её карточке.
    """
    from bot.callbacks import BroadcastCb

    bcs, dms = await asyncio.gather(
        pool.fetch(
            """SELECT b.id, b.bot_id, b.sent_count, b.failed_count, b.total_users, b.status
               FROM broadcasts b JOIN managed_bots m ON m.bot_id = b.bot_id
               WHERE m.added_by=$1 AND b.status IN ('pending','running')
               ORDER BY b.created_at DESC LIMIT 3""",
            uid,
        ),
        pool.fetch(
            """SELECT id, name, sent_count, fail_count, total_targets, status
               FROM dm_campaigns
               WHERE owner_id=$1 AND status IN ('running','paused')
               ORDER BY created_at DESC LIMIT 3""",
            uid,
        ),
    )
    buttons: list = []
    for b in bcs:
        done = int(b["sent_count"] or 0) + int(b["failed_count"] or 0)
        total = int(b["total_users"] or 0)
        label = (
            f"📢 Рассылка идёт: {done} из {total}" if b["status"] == "running" and total
            else "📢 Рассылка в очереди"
        )
        buttons.append((label, BroadcastCb(action="detail", bot_id=b["bot_id"], broadcast_id=b["id"])))
    paused_dm = 0
    for d in dms:
        name = str(d["name"] or "без названия")
        if len(name) > 24:
            name = name[:23] + "…"
        if d["status"] == "paused":
            paused_dm += 1
            label = f"⏸ «{name}» на паузе"
        else:
            done = int(d["sent_count"] or 0) + int(d["fail_count"] or 0)
            label = f"📨 «{name}»: {done} из {int(d['total_targets'] or 0)}"
        buttons.append((label, DmCb(action="detail", campaign_id=d["id"])))
    if not buttons:
        return "\n\n<i>Сейчас ничего не отправляется.</i>", []
    parts = []
    if bcs:
        n = len(bcs)
        parts.append(f"📢 {n} {plural(n, 'рассылка', 'рассылки', 'рассылок')} через бота")
    running_dm = len(dms) - paused_dm
    if running_dm:
        parts.append(f"📨 {running_dm} {plural(running_dm, 'кампания', 'кампании', 'кампаний')} в личку")
    if paused_dm:
        parts.append(f"⏸ {paused_dm} на паузе")
    return "\n\n<i>Сейчас идёт: " + " · ".join(parts) + "</i>", buttons


@router.callback_query(BmCb.filter(F.action == "tools"))
async def cb_tools(callback: CallbackQuery) -> None:
    """Прежнее меню по модулям — целиком, за одной кнопкой."""
    await safe_answer(callback)
    await _edit(callback, _TOOLS_MENU_TEXT, _tools_kb())


# ── Assets ────────────────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "assets"))
async def cb_assets(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    spawn(
        _fire_cross_nav(pool, callback.from_user.id, "menu", 0, "assets", 0)
    )
    await _edit(
        callback,
        "🏗 <b>Активы и сети — ваша инфраструктура</b>\n\n"
        "📱 <b>Аккаунты</b> — Telegram-аккаунты для операций\n"
        "🤖 <b>Мои боты</b> — боты с аудиторией, рассылками, воронками\n"
        "📡 <b>Каналы</b> — создание, импорт, публикация\n"
        "👥 <b>Группы</b> — создание и управление группами\n"
        "🔗 <b>Кластеры</b> — объединить аккаунты в сеть для совместных операций\n"
        "🌐 <b>Экосистемы</b> — сети каналов и ботов для перекрёстного роста",
        _assets_kb(),
    )


# ── Infrastructure (alias, backward compat) ───────────────────────────────


@router.callback_query(BmCb.filter(F.action == "infrastructure"))
async def cb_infrastructure(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    spawn(
        _fire_cross_nav(pool, callback.from_user.id, "menu", 0, "assets", 0)
    )
    await _edit(
        callback,
        "🏗 <b>Активы и сети — ваша инфраструктура</b>\n\n"
        "📱 <b>Аккаунты</b> — Telegram-аккаунты для операций\n"
        "🤖 <b>Мои боты</b> — боты с аудиторией, рассылками, воронками\n"
        "📡 <b>Каналы</b> — создание, импорт, публикация\n"
        "👥 <b>Группы</b> — создание и управление группами\n"
        "🔗 <b>Кластеры</b> — объединить аккаунты в сеть\n"
        "🌐 <b>Экосистемы</b> — сети каналов и ботов",
        _assets_kb(),
    )


# ── Analytics ─────────────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "analytics"))
async def cb_analytics(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    spawn(
        _fire_cross_nav(pool, callback.from_user.id, "menu", 0, "analytics", 0)
    )
    user_plan = await _get_user_plan(pool, callback.from_user.id)
    await _edit(
        callback,
        "📊 <b>Аналитика — позиции, SEO, конкуренты, поведение</b>\n\n"
        "🔎 <b>Ключевые слова</b> — по каким запросам находят ваш бот\n"
        "📊 <b>Позиции</b> — история позиций в поиске Telegram\n"
        "🏆 <b>Конкуренты</b> — анализ конкурирующих ботов\n"
        "📈 <b>SEO-аудит</b> — оптимизация каналов под поиск\n"
        "🎯 <b>Разведка рекламы</b> — анализ рекламы и таргетинга\n"
        "🧬 <b>ДНК аудитории</b> — поведенческий профиль\n"
        "🕸️ <b>Граф связей</b> — топология ваших активов\n"
        "📅 <b>Анализ регистраций</b> — возраст аккаунтов в аудитории\n"
        "🔔 <b>Алерты</b> — уведомления о резких изменениях\n"
        "📋 <b>Отчёты</b> — сводные данные по операциям и позициям",
        _analytics_kb(user_plan),
    )


# ── Visibility (alias, backward compat) ───────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "visibility"))
async def cb_visibility(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    user_plan = await _get_user_plan(pool, callback.from_user.id)
    await _edit(
        callback,
        "📊 <b>Аналитика — позиции, SEO, конкуренты</b>\n\n"
        "🔍 <b>Ключевые слова</b> — по каким запросам находят ваш бот\n"
        "📊 <b>Позиции</b> — история позиций в поиске Telegram\n"
        "🏆 <b>Конкуренты</b> — анализ конкурирующих ботов\n"
        "📈 <b>SEO</b> — оптимизация каналов под поиск\n"
        "🔔 <b>Алерты</b> — уведомления о резких изменениях\n"
        "🧠 <b>Поведение</b> — внимание, привычки, связи в экосистеме [💎 подписка]\n"
        "🗺️ <b>Топология</b> — граф связей активов",
        _analytics_kb(user_plan),
    )


# ── Operations ────────────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "operations"))
async def cb_operations(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    spawn(
        _fire_cross_nav(pool, callback.from_user.id, "menu", 0, "operations", 0)
    )

    user_plan = await _get_user_plan(pool, callback.from_user.id)

    # Unified infrastructure state via orchestrator
    infra_line = ""
    try:
        from services import infra_orchestrator

        state = await infra_orchestrator.get_state(pool, callback.from_user.id)
        parts = []
        if state.queue_running:
            parts.append(f"🔄 {state.queue_running} выполняется")
        if state.queue_pending:
            parts.append(f"⏳ {state.queue_pending} в очереди")
        accs_ready = state.account_available
        if accs_ready is not None:
            parts.append(f"📱 {accs_ready} акк. готовы")
        p_emoji = state.pressure_emoji
        p_score = state.pressure_score
        if p_score > 0:
            parts.append(f"Риск бана: {p_emoji} {p_score}")
        if parts:
            infra_line = "\n\n<i>" + " · ".join(parts) + "</i>"
        if state.recommendations:
            import html as _html

            rec_text = _html.escape(state.recommendations[0].get("text", ""))
            if rec_text:
                infra_line += f"\n💡 <i>{rec_text}</i>"
    except Exception:
        log_exc_swallow(log, "botmother_menu: infra_orchestrator state fetch failed")

    await _edit(
        callback,
        "⚡ <b>Операции — жалобы, публикация, массовые действия</b>\n\n"
        "⚔️ <b>Массовые жалобы</b> — целевые зачистки по каналам и группам [💎 подписка]\n"
        "🌍 <b>Гео-сеть: создать</b> — массово СОЗДАЁТ новые каналы/группы/боты по городам [💎 подписка]\n"
        "📤 <b>Публикация</b> — массовая публикация во все каналы\n"
        "✍️ <b>Быстрый пост</b> — пошаговый мастер публикации\n"
        "⚡ <b>Массовые действия</b> — вступление и выход, массовая правка, инвайт\n"
        "🔗 <b>Связки (бот+каналы)</b> — объединяет ВАШИ бота+каналы+группы в одну воронку\n"
        "🎁 <b>Подарки</b> — перевод подарков между аккаунтами\n"
        "📋 <b>Очередь</b> — текущие и завершённые операции\n"
        "⏱️ <b>Планировщик</b> — запустить операцию по расписанию" + infra_line,
        _operations_kb(user_plan),
    )


# ── Ops Dashboard (BmCb action="ops") ────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "ops"))
async def cb_ops_dashboard(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    """Operation dashboard: running count, recent history (last 5), quick actions."""
    try:
        await safe_answer(callback)
    except Exception as e:
        log.warning("cb_ops_dashboard safe_answer: %s", e)
    user_id = callback.from_user.id

    running_count = 0
    pending_count = 0
    recent_ops: list = []
    try:
        stats = await pool.fetchrow(
            """SELECT
                   COUNT(*) FILTER (WHERE status='running') AS running_cnt,
                   COUNT(*) FILTER (WHERE status='pending') AS pending_cnt
               FROM operation_queue WHERE owner_id=$1""",
            user_id,
        )
        if stats:
            running_count = stats["running_cnt"] or 0
            pending_count = stats["pending_cnt"] or 0
    except Exception:
        log_exc_swallow(log, "ops_dashboard: failed to fetch operation counts")

    try:
        recent_ops = await pool.fetch(
            "SELECT id, op_type, status, done_items, total_items, created_at, "
            "finished_at, last_error, retry_count, max_retries "
            "FROM operation_queue WHERE owner_id=$1 "
            "ORDER BY created_at DESC LIMIT 5",
            user_id,
        )
    except Exception:
        log_exc_swallow(log, "ops_dashboard: failed to fetch recent operations")
        recent_ops = []

    # Иконки статусов — из services/op_status, а не своей картой: три местные
    # копии в этом файле не знали про 'partial', 'paused' и 'waiting_approval',
    # и каждый такой статус рисовался знаком вопроса. А 'partial' стал обычным
    # делом: им закрывается операция, оборвавшаяся на половине работы (нехватка
    # аккаунтов, исчерпанные перезапуски, сбой до старта, зависший прогон).

    lines = ["<b>📊 Дашборд операций</b>\n"]
    if running_count > 0 or pending_count > 0:
        parts = []
        if running_count:
            parts.append(f"🔄 {running_count} выполняется")
        if pending_count:
            parts.append(f"⏳ {pending_count} в очереди")
        lines.append("<i>" + " · ".join(parts) + "</i>\n")
    else:
        lines.append("<i>Активных операций нет</i>\n")

    kb = InlineKeyboardBuilder()

    if recent_ops:
        lines.append("<b>Последние операции:</b>")
        failed_count = 0
        for op in recent_ops:
            icon = _ost.icon(op["status"])
            otype = html.escape(_op_name(op["op_type"]))
            done = op["done_items"] or 0
            total = op["total_items"] or 0
            created = op["created_at"].strftime("%d.%m %H:%M") if op["created_at"] else "—"
            retry_count = op["retry_count"] or 0
            # Ноль — «не повторять»: иначе операция без ретраев никогда не
            # показывалась исчерпавшей попытки (max_retries > 0 ниже).
            max_retries = 3 if op["max_retries"] is None else int(op["max_retries"])
            is_dead = op["status"] == "failed" and max_retries > 0 and retry_count >= max_retries

            if op["status"] == "running" and total:
                pct = round(100 * done / total) if total else 0
                progress = f" [{done}/{total} {pct}%]"
            elif op["status"] == "done":
                progress = f" [{done}/{total}]" if total else ""
            elif op["status"] == "failed":
                err = (op["last_error"] or "")[:50]
                progress = f" — <i>{html.escape(err)}</i>" if err else ""
            else:
                progress = f" [{total} эл.]" if total else ""

            dead_mark = "☠️ " if is_dead else ""
            lines.append(f"{dead_mark}{icon} <b>{otype}</b> #{op['id']}{progress} <i>{created}</i>")

            # Action buttons per operation
            if op["status"] in ("pending", "running"):
                kb.button(
                    text=f"❌ Отменить #{op['id']}",
                    callback_data=BmCb(action="op_cancel", op_id=op["id"]),
                )
            elif op["status"] == "failed":
                btn_label = f"🔄 Перезапустить #{op['id']}" if is_dead else f"🔄 Повторить #{op['id']}"
                kb.button(
                    text=btn_label,
                    callback_data=BmCb(action="op_retry", op_id=op["id"]),
                )
                failed_count += 1

        if failed_count > 1:
            kb.button(
                text=f"🔄 Повторить все ошибки",
                callback_data=BmCb(action="ops_retry_all_failed"),
            )
    else:
        lines.append("<i>Операций пока нет. Запустите операцию через меню.</i>")

    lines.append("")
    kb.button(text="📋 Полная очередь", callback_data=MassOpCb(action="queue", op_type="all", page=0))
    kb.button(text="📊 Отчёты", callback_data=BmCb(action="op_reports"))
    kb.button(text="🔄 Обновить", callback_data=BmCb(action="ops"))
    kb.button(text="◀️ Операции", callback_data=BmCb(action="operations"))
    kb.adjust(1)
    await _edit(callback, "\n".join(lines), kb.as_markup())


@router.callback_query(BmCb.filter(F.action == "ops_retry_all_failed"))
async def cb_ops_retry_all_failed(
    callback: CallbackQuery,
    pool: asyncpg.Pool,
) -> None:
    """Retry ALL failed operations for this user from the ops dashboard."""
    user_id = callback.from_user.id
    # Через шину, а не сбросом строк: сырой сброс ставил операции в работу мимо
    # гейта тарифа, предохранителя Ban Weather и дедупа, без потолка и с
    # обнулением done_items (память о сделанном терялась).
    from services import operation_bus as _obus

    try:
        res = await _obus.resubmit_unfinished(pool, user_id)
    except Exception as e:
        await callback.answer(f"Не удалось повторить: {owner_error(e, html_escape=False)}", show_alert=True)
        return
    reset_count = int(res.get("retried") or 0)
    if reset_count == 0:
        if int(res.get("plan_blocked") or 0):
            await callback.answer(
                "Эти операции недоступны на вашем тарифе — повтор не поставлен.",
                show_alert=True)
            return
        if res.get("receipt_source_busy") or res.get("receipt_pending"):
            message = (_obus.DEAD_LETTER_SOURCE_BUSY_MESSAGE if res.get("receipt_source_busy")
                       else _obus.DEAD_LETTER_RECEIPT_PENDING_MESSAGE)
            await callback.answer(message, show_alert=True)
            return
        await callback.answer("Нет неудачных операций для повторного запуска.", show_alert=True)
        return
    await callback.answer(
        f"✅ {reset_count} операц{'ия' if reset_count == 1 else 'ии' if 2 <= reset_count <= 4 else 'ий'} "
        f"поставлено в очередь повторно.",
        show_alert=True,
    )
    # Re-render dashboard
    from bot.callbacks import BmCb as _BmCb
    await cb_ops_dashboard(callback, _BmCb(action="ops"), pool)


# ── Comms ─────────────────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "comms"))
async def cb_comms(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    if not await require_plan(pool, callback.from_user.id, "paid"):
        await _edit(
            callback,
            locked_text("Рассылки и связь", "paid"),
            subscription_locked_markup("paid", back_callback=BmCb(action="main")),
        )
        return
    await _edit(
        callback,
        "📢 <b>Рассылки и связь</b>\n\n"
        "📢 <b>Рассылка по боту</b> — разослать сообщение всем подписчикам бота\n"
        "🌐 <b>Сетевая рассылка</b> — рассылка через несколько ботов одновременно\n"
        "📨 <b>Личные сообщения</b> — писать напрямую через Telegram-аккаунты\n"
        "📅 <b>Расписание</b> — запланированные рассылки по времени\n"
        "💬 <b>Диалоги с ботом</b> — отвечать пользователям от имени бота\n"
        "🤖 <b>Авто-ответы</b> — автоматические ответы по ключевым словам\n"
        "🔗 <b>Воронки</b> — автоматические цепочки сообщений",
        _comms_kb(),
    )


# ── Broadcasts (alias, backward compat) ───────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "broadcasts"))
async def cb_broadcasts(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    if not await require_plan(pool, callback.from_user.id, "paid"):
        await _edit(
            callback,
            locked_text("Рассылки и связь", "paid"),
            subscription_locked_markup("paid", back_callback=BmCb(action="main")),
        )
        return
    await _edit(
        callback,
        "📢 <b>Рассылки и связь</b>\n\n"
        "📢 <b>Рассылка по боту</b> — разослать сообщение всем подписчикам бота\n"
        "🌐 <b>Сетевая рассылка</b> — рассылка через несколько ботов одновременно\n"
        "📨 <b>Личные сообщения</b> — писать напрямую через Telegram-аккаунты\n"
        "📅 <b>Расписание</b> — запланированные рассылки по времени\n"
        "💬 <b>Диалоги с ботом</b> — отвечать пользователям от имени бота\n"
        "🤖 <b>Авто-ответы</b> — автоматические ответы по ключевым словам\n"
        "🔗 <b>Воронки</b> — автоматические цепочки сообщений",
        _comms_kb(),
    )


# ── Inbox (alias, backward compat) ────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "inbox"))
async def cb_inbox(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await _edit(
            callback,
            locked_text("Входящие и диалоги", "starter"),
            subscription_locked_markup("starter", back_callback=BmCb(action="main")),
        )
        return
    await _edit(
        callback,
        "📢 <b>Рассылки и связь</b>\n\n"
        "💬 <b>Диалоги с ботом</b> — отвечать пользователям от имени бота\n"
        "📢 <b>Авто-ответы</b> — автоматические ответы по ключевым словам\n"
        "🔗 <b>Воронки</b> — автоматические цепочки сообщений",
        _comms_kb(),
    )


# ── Monitoring ────────────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "monitoring"))
async def cb_monitoring(callback: CallbackQuery, callback_data: BmCb) -> None:
    await safe_answer(callback)
    await _edit(
        callback,
        "🛡️ <b>Мониторинг и защита — состояние, прокси, движки</b>\n\n"
        "❤️ <b>Здоровье</b> — статистика и состояние аккаунтов\n"
        "🔥 <b>Прогрев</b> — подготовка новых аккаунтов к работе\n"
        "👥 <b>Парсер аудитории</b> — сбор участников из каналов и групп\n"
        "🧹 <b>Очиститель</b> — сброс аккаунта перед переназначением\n"
        "🌐 <b>Прокси</b> — управление прокси для аккаунтов\n"
        "📊 <b>Инфра-аналитика</b> — расширенная статистика инфраструктуры\n"
        "👻 <b>Призрак</b> — невидимые операции без следов активности\n"
        "🛡️ <b>Защита аккаунтов</b> — риск бана по каждому аккаунту и авто-пауза до ограничений",
        _monitoring_kb(),
    )


# ── Рост & Продвижение ────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "growth"))
async def cb_growth(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    user_plan = await _get_user_plan(pool, callback.from_user.id)
    await _edit(
        callback,
        "🚀 <b>Рост и продвижение</b>\n\n"
        "🚀 <b>Продвижение ботов</b> — вывод в топ поиска Telegram\n"
        "   <i>Склад ботов → 21 день созревания → накрутка → топ</i>\n\n"
        "⭐ <b>Звёзды</b> — A/B тесты и заработок на Telegram Stars\n"
        "🕸️ <b>Сеть контента</b> — сетка контента по расписанию\n"
        "⚡ <b>Авто-воронки</b> — автоматические воронки привлечения\n"
        "📖 <b>Нарратив</b> — сюжетные кампании\n"
        "🔀 <b>Клон и адаптация</b> — копирование и адаптация контента",
        _growth_kb(user_plan),
    )


# ── AI Assistant (backward compat) ────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "ai_assistant"))
async def cb_ai_assistant(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    if not await require_plan(pool, callback.from_user.id, "enterprise"):
        await _edit(
            callback,
            locked_text("AI-помощник", "enterprise"),
            subscription_locked_markup("enterprise", back_callback=BmCb(action="settings")),
        )
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="🤖 Открыть AI-ассистент", callback_data=AiCb(action="start"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="settings"))
    kb.adjust(1)
    await _edit(
        callback,
        "<b>🤖 ИИ Помощник</b>\n\nНейросеть для создания текстов и управления ботами.",
        kb.as_markup(),
    )


# ── Billing (backward compat) ─────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "billing"))
async def cb_billing(callback: CallbackQuery, callback_data: BmCb) -> None:
    await safe_answer(callback)
    kb = InlineKeyboardBuilder()
    kb.button(text="💳 Управление подпиской", callback_data=SubCb(action="menu"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="settings"))
    kb.adjust(1)
    await _edit(
        callback,
        "<b>💳 Подписка</b>\n\nУправление тарифным планом и оплата.",
        kb.as_markup(),
    )


# ── Referral (backward compat) ────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "referral"))
async def cb_referral(callback: CallbackQuery, callback_data: BmCb) -> None:
    await safe_answer(callback)
    kb = InlineKeyboardBuilder()
    kb.button(text="👥 Реферальная программа", callback_data=RefCb(action="menu"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="settings"))
    kb.adjust(1)
    await _edit(
        callback,
        "<b>👥 Реферальная программа</b>\n\nПриглашайте друзей и получайте бонусы.",
        kb.as_markup(),
    )


# ── Settings ──────────────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "settings"))
async def cb_settings(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    user_plan = await _get_user_plan(pool, callback.from_user.id)
    await _edit(
        callback,
        "⚙️ <b>Настройки</b>\n\n"
        "💳 <b>Подписка и тариф</b> — тарифный план, оплата, активация\n"
        "👥 <b>Рефералы</b> — приглашайте друзей и получайте бонусы\n"
        "🤖 <b>ИИ-ассистент</b> — нейросеть для создания контента [💎 подписка]\n"
        "🔔 <b>Уведомления</b> — алерты, позиции, ошибки\n"
        "🤖 <b>Команды бота</b> — настройка /start, /help и других команд\n"
        "📄 <b>Шаблоны</b> — сохранённые конфигурации операций\n"
        "🏢 <b>Пространства</b> — совместная работа в команде [💎 подписка]\n"
        "🔑 <b>API доступ</b> — ключи и подключения к внешним системам\n"
        "🎭 <b>Персоны</b> — цифровые персоны и их настройка\n"
        "🧠 <b>ИИ Память</b> — память системы по каждому боту",
        _settings_kb(user_plan),
    )


# ── Bulk operations ───────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "bulk_ops"))
async def cb_bulk_ops(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    user_plan = await _get_user_plan(pool, callback.from_user.id)
    await _edit(
        callback,
        "⚡ <b>Массовые действия</b>\n\n"
        "Массовые операции позволяют управлять множеством объектов одновременно.\n\n"
        "🤖 <b>Боты</b> — массовое редактирование, клонирование настроек\n"
        "📡 <b>Каналы</b> — массовое вступление и выход, приглашение участников\n"
        "📱 <b>Аккаунты</b> — операции через Telegram-аккаунты\n\n"
        "<i>Все операции выполняются с умными задержками для защиты аккаунтов.</i>\n\n"
        "Выберите тип:",
        _bulk_ops_kb(user_plan),
    )


# ── Bot picker (Visibility / Inbox / Settings) ───────────────────────────

_PICK_META = {
    "rank": ("🔍 Трекер позиций", "analytics"),
    "relay": ("💬 Входящие диалоги", "comms"),
    "ar": ("📢 Авто-ответы", "comms"),
    "fn": ("🔗 Воронки", "comms"),
    "cmd": ("🤖 Команды бота", "settings"),
}


@router.callback_query(BmCb.filter(F.action == "pick_bot_for"))
async def cb_pick_bot_for(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    sub = callback_data.sub or ""
    title, back_action = _PICK_META.get(sub, ("Выберите бота", "main"))

    bots = await db.get_bots(pool, callback.from_user.id)
    if not bots:
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=BmCb(action=back_action))
        await _edit(
            callback,
            f"<b>{title}</b>\n\nУ вас нет ботов. Сначала добавьте бота через <b>🤖 Мои боты → ➕ Добавить</b>.",
            no_bots_kb(back=BmCb(action=back_action)),
        )
        return

    kb = InlineKeyboardBuilder()
    _shown = _cap(bots)
    for bot in _shown:
        name = html.escape(
            bot.get("username") or bot.get("first_name") or f"id{bot['bot_id']}"
        )
        if sub == "rank":
            cd = RankCb(action="menu", bot_id=bot["bot_id"])
        elif sub == "relay":
            cd = RelayCb(action="menu", bot_id=bot["bot_id"])
        elif sub == "fn":
            cd = FunnelCb(action="list", bot_id=bot["bot_id"])
        elif sub == "cmd":
            cd = CommandsCb(action="menu", bot_id=bot["bot_id"])
        else:  # ar
            cd = AutoReplyCb(action="menu", bot_id=bot["bot_id"])
        kb.button(text=f"🤖 @{name}", callback_data=cd)
    _cap_note(kb, bots, _shown, what="bot")
    kb.button(text="◀️ Назад", callback_data=BmCb(action=back_action))
    kb.adjust(1)

    await _edit(callback, f"<b>{title}</b>\n\nВыберите бота:", kb.as_markup())


# ── Alerts (Visibility → Alerts) ─────────────────────────────────────────


# Тип события в «Алертах» печатался кодом из базы: «account_flood_risk»,
# «channel_search_hidden», «drift_detected». Владелец английского не читает.
# Типы собираются как «<что>_<что случилось>» (entity_restriction_check.
# event_type_for), поэтому перевод — из двух половин; незнакомое — общей
# фразой, а не кодом.
_ALERT_EXACT = {
    "ban_detected": "Аккаунт забанен",
    "session_dead": "Сессия аккаунта умерла",
    "account_restricted": "Аккаунт ограничен Telegram",
    "account_flood_risk": "Аккаунт часто ловит флуд-лимиты",
    "dm_restricted": "Аккаунту закрыли личные сообщения",
    "invite_degraded": "Инвайты стали проходить хуже",
    "search_drop": "Бот выпал из поиска",
    "search_position_drop": "Бот опустился в поиске",
    "drift_detected": "Канал изменили вне Infragram",
}
_ALERT_WHO = {"channel": ("Канал", 0), "group": ("Группа", 1), "bot": ("Бот", 0),
              "account": ("Аккаунт", 0), "entity": ("Ресурс", 0)}
# (мужской род, женский род): «Группа скрыта», а не «Группа скрыт».
_ALERT_WHAT = {
    "restricted": ("ограничен Telegram", "ограничена Telegram"),
    "search_hidden": ("скрыт из поиска", "скрыта из поиска"),
    "unreachable": ("недоступен снаружи", "недоступна снаружи"),
    "geoban": ("заблокирован в части стран", "заблокирована в части стран"),
    "banned": ("забанен", "забанена"),
}


def _alert_ru(event_type: str | None) -> str:
    code = str(event_type or "")
    if code in _ALERT_EXACT:
        return _ALERT_EXACT[code]
    who, _, what = code.partition("_")
    if who in _ALERT_WHO and what in _ALERT_WHAT:
        name, fem = _ALERT_WHO[who]
        return f"{name} {_ALERT_WHAT[what][fem]}"
    return "Событие безопасности"


@router.callback_query(BmCb.filter(F.action == "alerts"))
async def cb_alerts(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    page = callback_data.page
    limit = 10
    offset = page * limit
    user_id = callback.from_user.id

    try:
        rows = await pool.fetch(
            "SELECT severity, event_type, details, created_at, account_id, bot_id "
            "FROM restriction_events WHERE owner_id=$1 "
            "ORDER BY created_at DESC, id DESC LIMIT $2 OFFSET $3",
            user_id,
            limit,
            offset,
        )
    except Exception:
        rows = []
    try:
        total = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM restriction_events WHERE owner_id=$1", user_id
            )
            or 0
        )
    except Exception:
        total = 0

    if not rows and page == 0:
        kb = InlineKeyboardBuilder()
        kb.button(text="🔄 Обновить", callback_data=BmCb(action="alerts"))
        kb.button(text="◀️ Назад", callback_data=BmCb(action="analytics"))
        kb.adjust(1)
        await _edit(
            callback,
            "<b>🔔 Алерты</b>\n\nАлертов нет. Система работает нормально. ✅",
            kb.as_markup(),
        )
        return

    # Resolve account/bot names for alerts
    acc_ids = [r["account_id"] for r in rows if r.get("account_id")]
    bot_ids_a = [r["bot_id"] for r in rows if r.get("bot_id")]
    acc_names: dict[int, str] = {}
    bot_names_a: dict[int, str] = {}
    if acc_ids:
        try:
            for a in await pool.fetch(
                "SELECT id, COALESCE(phone, username, id::text) AS nm FROM tg_accounts WHERE id=ANY($1)",
                acc_ids,
            ):
                acc_names[a["id"]] = a["nm"]
        except Exception as e:
            log.warning("cb_alerts resolve acc_names: %s", e)
    if bot_ids_a:
        try:
            for b in await pool.fetch(
                "SELECT bot_id, COALESCE(username, first_name, bot_id::text) AS nm FROM managed_bots WHERE bot_id=ANY($1)",
                bot_ids_a,
            ):
                bot_names_a[b["bot_id"]] = b["nm"]
        except Exception as e:
            log.warning("cb_alerts resolve bot_names: %s", e)

    sev_emoji = {"info": "ℹ️", "warning": "⚠️", "critical": "🚨"}
    lines = []
    for r in rows:
        emoji = sev_emoji.get(r["severity"], "🔔")
        dt = r["created_at"].strftime("%d.%m %H:%M")
        if r.get("account_id"):
            entity = acc_names.get(r["account_id"], f"аккаунт #{r['account_id']}")
        elif r.get("bot_id"):
            entity = f"@{bot_names_a.get(r['bot_id'], str(r['bot_id']))}"
        else:
            entity = "—"
        etype = html.escape(_alert_ru(r["event_type"]))
        lines.append(f"{emoji} <code>{dt}</code> {etype} ({html.escape(entity)})")

    total_pages = max(1, -(-total // limit))
    text = f"<b>🔔 Алерты</b>  стр. {page + 1}/{total_pages}\n\n" + "\n".join(lines)

    kb = InlineKeyboardBuilder()
    nav_count = 0
    if page > 0:
        kb.button(text="◀️", callback_data=BmCb(action="alerts", page=page - 1))
        nav_count += 1
    if (page + 1) * limit < total:
        kb.button(text="▶️", callback_data=BmCb(action="alerts", page=page + 1))
        nav_count += 1
    kb.button(text="🗑 Очистить всё", callback_data=BmCb(action="alerts_clear"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="analytics"))
    adjustments = ([nav_count] if nav_count > 0 else []) + [1, 1]
    kb.adjust(*adjustments)
    await _edit(callback, text, kb.as_markup())


@router.callback_query(BmCb.filter(F.action == "alerts_clear"))
async def cb_alerts_clear(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """Спросить перед очисткой: «Очистить всё» стирает ВСЮ историю ограничений.

    Одно нажатие сносило журнал restriction_events целиком и без вопроса. Это
    история банов и ограничений аккаунтов — то, по чему потом разбирают, что
    именно привело к бану; восстановить её нечем. Соседняя кнопка на этом же
    экране — «Назад», промах стоит всей истории.
    """
    await safe_answer(callback)
    try:
        total = await pool.fetchval(
            "SELECT COUNT(*) FROM restriction_events WHERE owner_id=$1",
            callback.from_user.id,
        ) or 0
    except Exception:
        total = 0
    if not total:
        await callback.answer("Алертов нет — очищать нечего.", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    kb.button(text=f"🗑 Да, удалить {total}", callback_data=BmCb(action="alerts_clear_do"))
    kb.button(text="◀️ Отмена", callback_data=BmCb(action="alerts"))
    kb.adjust(1)
    await _edit(
        callback,
        f"⚠️ <b>Удалить всю историю ограничений?</b>\n\n"
        f"Записей: <b>{total}</b>. Это журнал банов и ограничений ваших "
        f"аккаунтов — по нему разбирают, что привело к бану. "
        f"Восстановить его нельзя.",
        kb.as_markup(),
    )


@router.callback_query(BmCb.filter(F.action == "alerts_clear_do"))
async def cb_alerts_clear_do(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    try:
        await pool.execute(
            "DELETE FROM restriction_events WHERE owner_id=$1", callback.from_user.id
        )
    except Exception:
        await callback.answer("⚠️ Не удалось очистить предупреждения. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    await callback.answer("Алерты очищены", show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад", callback_data=BmCb(action="analytics"))
    await _edit(callback, "<b>🔔 Алерты</b>\n\nВсе алерты очищены.", kb.as_markup())


# ── Visibility Reports ────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "vis_reports"))
async def cb_vis_reports(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await _edit(
            callback,
            locked_text("Отчёты", "starter"),
            subscription_locked_markup(
                "starter", back_callback=BmCb(action="analytics")
            ),
        )
        return
    await _edit(callback, "⏳ <b>Загружаю отчёты…</b>")
    user_id = callback.from_user.id

    # ── Section 1: Operation audit summary (last 7 days) ──────────────────
    audit_section = ""
    try:
        audit_stats = await pool.fetchrow(
            """SELECT
                   COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE result = 'success') AS success_cnt,
                   COUNT(*) FILTER (WHERE result != 'success') AS fail_cnt,
                   COUNT(DISTINCT account_id) AS unique_accounts,
                   ROUND(AVG(duration_ms) FILTER (WHERE duration_ms IS NOT NULL))::int AS avg_ms
               FROM operation_audit
               WHERE owner_id = $1
                 AND occurred_at > now() - INTERVAL '7 days'""",
            user_id,
        )
        if audit_stats and (audit_stats["total"] or 0) > 0:
            total_a = audit_stats["total"] or 0
            succ_a = audit_stats["success_cnt"] or 0
            fail_a = audit_stats["fail_cnt"] or 0
            rate_a = round(succ_a / total_a * 100) if total_a else 0
            accs_a = audit_stats["unique_accounts"] or 0
            avg_ms = audit_stats["avg_ms"]
            avg_str = f"{avg_ms} мс" if avg_ms else "—"
            bar_filled = round(rate_a / 10)
            bar = "█" * bar_filled + "░" * (10 - bar_filled)
            audit_section = (
                "\n\n<b>📊 Операции (7 дней):</b>\n"
                f"  Всего: <b>{total_a}</b>  ✅ {succ_a}  ❌ {fail_a}\n"
                f"  <b>Успех: [{bar}] {rate_a}%</b>  ⏱ Среднее: {avg_str}\n"
                f"  Аккаунтов задействовано: <b>{accs_a}</b>"
            )
            # Top 5 actions by count
            try:
                top_actions = await pool.fetch(
                    """SELECT action,
                              COUNT(*) AS cnt,
                              COUNT(*) FILTER (WHERE result = 'success') AS ok_cnt
                       FROM operation_audit
                       WHERE owner_id = $1
                         AND occurred_at > now() - INTERVAL '7 days'
                       GROUP BY action
                       ORDER BY cnt DESC
                       LIMIT 5""",
                    user_id,
                )
                if top_actions:
                    audit_section += "\n  <i>Топ действий:</i>"
                    for row in top_actions:
                        ok_pct = (
                            round(row["ok_cnt"] / row["cnt"] * 100)
                            if row["cnt"]
                            else 0
                        )
                        audit_section += (
                            f"\n  • {html.escape(row['action'])}: "
                            f"{row['cnt']} ({ok_pct}% ок)"
                        )
            except Exception:
                log_exc_swallow(
                    log, "Не удалось получить топ действий из operation_audit"
                )
        else:
            audit_section = (
                "\n\n<b>📊 Операции (7 дней):</b>\n"
                "  <i>Нет данных — операции ещё не выполнялись.</i>"
            )
    except Exception:
        log_exc_swallow(log, "Не удалось загрузить статистику из operation_audit")

    # ── Section 2: Keyword position report ────────────────────────────────
    kws = await db.get_all_keywords_with_latest_ranking(pool, user_id)
    kw_section = ""

    if not kws:
        kw_section = (
            "\n\n<b>🔍 Позиции в поиске:</b>\n"
            "  <i>Нет отслеживаемых ключевых слов.</i>\n"
            "  Добавьте через <b>🔍 Ключевые слова</b>."
        )
    else:
        # Fetch 7-day position history for trend analysis
        kw_ids = [kw["keyword_id"] for kw in kws if kw.get("keyword_id")]
        trend_map: dict[int, dict] = {}
        if kw_ids:
            try:
                hist_rows = await pool.fetch(
                    """SELECT keyword_id,
                              MAX(position) FILTER (WHERE position IS NOT NULL) AS worst_7d,
                              MIN(position) FILTER (WHERE position IS NOT NULL) AS best_7d,
                              (array_agg(position ORDER BY checked_at DESC))[1] AS latest,
                              (array_agg(position ORDER BY checked_at DESC))[2] AS prev
                       FROM search_rankings
                       WHERE keyword_id = ANY($1)
                         AND checked_at > now() - INTERVAL '7 days'
                       GROUP BY keyword_id""",
                    kw_ids,
                )
                for r in hist_rows:
                    kid = r["keyword_id"]
                    latest = r["latest"]
                    prev = r["prev"]
                    if latest is not None and prev is not None:
                        if latest < prev:
                            arrow = "↗️"
                        elif latest > prev:
                            arrow = "↘️"
                        else:
                            arrow = "→"
                    else:
                        arrow = "—"
                    trend_map[kid] = {
                        "best": r["best_7d"],
                        "worst": r["worst_7d"],
                        "arrow": arrow,
                    }
            except Exception:
                log_exc_swallow(
                    log, "Не удалось построить данные тренда поисковых позиций"
                )

        by_bot: dict[str, list] = {}
        for kw in kws:
            bot_u = kw["bot_username"] or f"id{kw['bot_id']}"
            by_bot.setdefault(bot_u, []).append(kw)

        kw_lines: list[str] = ["\n\n<b>🔍 Позиции в поиске:</b>"]
        for bot_u, items in by_bot.items():
            kw_lines.append(f"<b>@{html.escape(bot_u)}</b>")
            for kw in items:
                pos = kw["position"]
                kid = kw.get("keyword_id")
                td = trend_map.get(kid, {})
                if pos is None:
                    pos_str = "—"
                elif pos <= 3:
                    pos_str = f"🥇 #{pos}"
                elif pos <= 10:
                    pos_str = f"🟢 #{pos}"
                elif pos <= 30:
                    pos_str = f"🟡 #{pos}"
                else:
                    pos_str = f"🔴 #{pos}"
                kw_text = html.escape(kw["keyword"])
                arrow = td.get("arrow", "")
                best = td.get("best")
                trend_suffix = f" {arrow}" if arrow and arrow != "—" else ""
                best_suffix = (
                    f" <i>(лучш. #{best})</i>" if best and best != pos else ""
                )
                kw_lines.append(
                    f"  • {kw_text}: {pos_str}{trend_suffix}{best_suffix}"
                )
        kw_section = "\n".join(kw_lines)

    text = "<b>📋 Аналитический отчёт</b>" + audit_section + kw_section
    if len(text) > 4000:
        text = text[:3900] + "\n\n<i>... (показаны первые результаты)</i>"

    kb = InlineKeyboardBuilder()
    kb.button(text="📥 Скачать CSV позиций", callback_data=BmCb(action="vis_reports_csv"))
    kb.button(text="📊 Отчёты по операциям", callback_data=BmCb(action="op_reports"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="analytics"))
    kb.adjust(1)
    await _edit(callback, text, kb.as_markup())


@router.callback_query(BmCb.filter(F.action == "vis_reports_csv"))
async def cb_vis_reports_csv(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await callback.answer("⏳ Генерирую CSV…")
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await _edit(callback, locked_text("Экспорт отчётов", "starter"),
                    subscription_locked_markup("starter", back_callback=BmCb(action="vis_reports")))
        return
    import io
    from aiogram.types import BufferedInputFile

    try:
        rows = await pool.fetch(
            """SELECT k.keyword, b.username AS bot_username, sr.position, sr.checked_at
               FROM search_rankings sr
               JOIN tracked_keywords k ON k.id = sr.keyword_id
               JOIN managed_bots b ON b.bot_id = k.bot_id
               WHERE k.owner_id = $1
               ORDER BY sr.checked_at DESC
               LIMIT 500""",
            callback.from_user.id,
        )
    except Exception:
        rows = []

    if not rows:
        await callback.answer("Нет данных для экспорта", show_alert=True)
        return
    await callback.answer("⏳ Генерирую CSV…")

    buf = io.StringIO()
    writer = safe_csv_writer(buf)
    writer.writerow(["keyword", "bot", "position", "checked_at"])
    for r in rows:
        writer.writerow(
            [
                r["keyword"],
                r["bot_username"] or "",
                r["position"] if r["position"] is not None else "",
                str(r["checked_at"]) if r["checked_at"] else "",
            ]
        )

    data = buf.getvalue().encode("utf-8-sig")  # utf-8-sig для совместимости с Excel
    file = BufferedInputFile(data, filename="rankings.csv")
    await callback.message.answer_document(
        file,
        caption="📊 <b>Отчёт по позициям в поиске</b>\n"
        "<i>запрос, бот, позиция, время проверки — последние 500 записей</i>",
        parse_mode="HTML",
    )


# ── Operation Planner ─────────────────────────────────────────────────────

_OP_TYPE_LABELS = {
    "mass_publish": "📤 Публикация во все каналы",
    "bulk_bot_edit": "✏️ Редактирование всех ботов",
    "bulk_join": "🔗 Массовый вступ в каналы",
    "bulk_leave": "🚪 Массовый выход из каналов",
}


async def _show_planner_menu(
    callback: CallbackQuery,
    pool: asyncpg.Pool,
    state: FSMContext,
) -> None:
    """Главный экран планировщика — список запланированных операций."""
    await state.clear()
    uid = callback.from_user.id
    try:
        rows = await pool.fetch(
            """SELECT id, op_type, scheduled_for, status
               FROM operation_queue
               WHERE owner_id=$1
                 AND scheduled_for IS NOT NULL
                 AND status = 'pending'
               ORDER BY scheduled_for ASC
               LIMIT 10""",
            uid,
        )
    except Exception:
        log_exc_swallow(log, "Не удалось получить список запланированных операций")
        rows = []

    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Запланировать операцию", callback_data=BmCb(action="plan_new"))
    kb.button(text="📅 Расписание рассылок", callback_data=BmCb(action="schedules"))

    if rows:
        lines = ["<b>⏱️ Планировщик операций</b>\n\n<b>Запланировано:</b>"]
        for r in rows:
            label = _OP_TYPE_LABELS.get(r["op_type"], r["op_type"])
            ts = r["scheduled_for"]
            ts_str = ts.strftime("%d.%m %H:%M") if ts else "—"
            lines.append(f"• {label} — <b>{ts_str}</b>  [#{r['id']}]")
            kb.button(
                text=f"🗑 Отменить #{r['id']}",
                callback_data=BmCb(action="plan_cancel", sub=str(r["id"])),
            )
        text = "\n".join(lines)
    else:
        text = (
            "<b>⏱️ Планировщик операций</b>\n\n"
            "Нет запланированных операций.\n\n"
            "Нажмите <b>➕ Запланировать</b> чтобы поставить массовую операцию "
            "на конкретное время — она выполнится автоматически."
        )

    kb.button(text="◀️ Назад", callback_data=BmCb(action="operations"))
    kb.adjust(1)
    await _edit(callback, text, kb.as_markup())


@router.callback_query(BmCb.filter(F.action == "op_planner"))
async def cb_op_planner(
    callback: CallbackQuery,
    pool: asyncpg.Pool,
    state: FSMContext,
) -> None:
    await safe_answer(callback)
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await _edit(
            callback,
            locked_text("Планировщик операций", "starter"),
            subscription_locked_markup(
                "starter", back_callback=BmCb(action="operations")
            ),
        )
        return
    await _show_planner_menu(callback, pool, state)


@router.callback_query(BmCb.filter(F.action == "plan_new"))
async def cb_plan_new(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    kb = InlineKeyboardBuilder()
    for op_type, label in _OP_TYPE_LABELS.items():
        kb.button(text=label, callback_data=BmCb(action="plan_type", sub=op_type))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="op_planner"))
    kb.adjust(1)
    await _edit(
        callback,
        "<b>➕ Новая запланированная операция</b>\n\nВыберите тип операции:",
        kb.as_markup(),
    )


@router.callback_query(BmCb.filter(F.action == "plan_type"))
async def cb_plan_type(
    callback: CallbackQuery,
    callback_data: BmCb,
    state: FSMContext,
) -> None:
    op_type = callback_data.sub
    if op_type not in _OP_TYPE_LABELS:
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return
    await safe_answer(callback)
    await state.update_data(op_type=op_type)
    kb_cancel = InlineKeyboardBuilder()
    kb_cancel.button(text="❌ Отмена", callback_data=BmCb(action="op_planner"))

    if op_type == "mass_publish":
        await state.set_state(OpPlannerFSM.waiting_text)
        await callback.message.answer(
            "📝 <b>Текст публикации</b>\n\n"
            "Введите текст сообщения, которое будет опубликовано во все каналы.\n"
            "Поддерживается HTML-форматирование.",
            parse_mode="HTML",
            reply_markup=kb_cancel.as_markup(),
        )
    elif op_type in ("bulk_join", "bulk_leave"):
        await state.set_state(OpPlannerFSM.waiting_links)
        action_word = "вступить в" if op_type == "bulk_join" else "выйти из"
        await callback.message.answer(
            f"🔗 <b>Список каналов</b>\n\n"
            f"Введите каналы, из которых нужно {action_word},\n"
            f"по одному на строку:\n\n"
            f"<code>@channel1\n@channel2\nhttps://t.me/...</code>",
            parse_mode="HTML",
            reply_markup=kb_cancel.as_markup(),
        )
    else:
        # bulk_bot_edit — сразу к выбору времени
        await state.set_state(OpPlannerFSM.waiting_datetime)
        await callback.message.answer(
            "🕐 <b>Когда выполнить?</b>\n\n"
            "Введите дату и время в формате:\n"
            "<code>ДД.ММ.ГГГГ ЧЧ:ММ</code>  или  <code>ДД.ММ ЧЧ:ММ</code>\n\n"
            "Примеры:\n"
            "• <code>25.06.2026 14:30</code>\n"
            "• <code>25.06 14:30</code>  (текущий год)\n"
            "• <code>14:30</code>  (сегодня)\n\n"
            "<i>⏰ Время указывается в UTC (МСК = UTC+3)</i>",
            parse_mode="HTML",
            reply_markup=kb_cancel.as_markup(),
        )


@router.message(OpPlannerFSM.waiting_text)
async def fsm_plan_waiting_text(message: Message, state: FSMContext) -> None:
    text = message.text or message.caption or ""
    if not text.strip():
        await message.answer("⚠️ Текст не может быть пустым. Введите сообщение:", reply_markup=cancel_kb())
        return
    await state.update_data(publish_text=text.strip())
    await state.set_state(OpPlannerFSM.waiting_datetime)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=BmCb(action="op_planner"))
    await message.answer(
        "🕐 <b>Когда выполнить?</b>\n\n"
        "Введите дату и время:\n"
        "<code>ДД.ММ.ГГГГ ЧЧ:ММ</code>  или  <code>ДД.ММ ЧЧ:ММ</code>  или  <code>ЧЧ:ММ</code>\n\n"
        "<i>⏰ Время указывается в UTC (МСК = UTC+3)</i>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(OpPlannerFSM.waiting_links)
async def fsm_plan_waiting_links(message: Message, state: FSMContext) -> None:
    text = message.text or ""
    links = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not links:
        await message.answer("⚠️ Введите хотя бы одну ссылку или @username:", reply_markup=cancel_kb())
        return
    await state.update_data(links=links)
    await state.set_state(OpPlannerFSM.waiting_datetime)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=BmCb(action="op_planner"))
    await message.answer(
        f"✅ Добавлено {len(links)} каналов.\n\n"
        "🕐 <b>Когда выполнить?</b>\n\n"
        "Введите дату и время:\n"
        "<code>ДД.ММ.ГГГГ ЧЧ:ММ</code>  или  <code>ДД.ММ ЧЧ:ММ</code>  или  <code>ЧЧ:ММ</code>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


def _parse_datetime(text: str) -> datetime | None:
    """Парсим дату/время из ввода пользователя. Возвращает UTC datetime или None."""
    text = text.strip()
    now = datetime.now()
    formats = [
        ("%d.%m.%Y %H:%M", text),
        ("%d.%m %H:%M", text),
    ]
    # Только время — сегодня
    if len(text) <= 5 and ":" in text:
        formats.append(("%H:%M", text))

    for fmt, val in formats:
        try:
            if fmt == "%H:%M":
                dt = now.replace(hour=0, minute=0, second=0, microsecond=0)
                parts = val.split(":")
                dt = dt.replace(hour=int(parts[0]), minute=int(parts[1]))
            elif "%Y" not in fmt:
                dt = datetime.strptime(f"{val}.{now.year}", f"{fmt}.%Y")
            else:
                dt = datetime.strptime(val, fmt)
            # Возвращаем как UTC-aware
            return dt.replace(tzinfo=timezone.utc)
        except (ValueError, IndexError):
            continue
    return None


@router.message(OpPlannerFSM.waiting_datetime)
async def fsm_plan_waiting_datetime(
    message: Message,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    dt = _parse_datetime(message.text or "")
    if dt is None:
        await message.answer(
            "⚠️ Не удалось распознать дату. Используйте формат:\n"
            "<code>ДД.ММ.ГГГГ ЧЧ:ММ</code>  или  <code>ЧЧ:ММ</code>",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return

    now_utc = datetime.now(timezone.utc)
    if dt <= now_utc:
        await message.answer("⚠️ Время должно быть в будущем. Попробуйте ещё раз:", reply_markup=cancel_kb())
        return

    sd = await state.get_data()
    op_type = sd.get("op_type", "")
    publish_text = sd.get("publish_text", "")
    label = _OP_TYPE_LABELS.get(op_type, op_type)
    ts_str = dt.strftime("%d.%m.%Y %H:%M")

    # Сохраняем распарсенное время в state
    await state.update_data(scheduled_for_iso=dt.isoformat())

    links = sd.get("links", [])
    # Показываем preview + кнопки confirm/cancel
    preview_lines = [
        "<b>⏱️ Подтверждение</b>\n",
        f"Операция: <b>{label}</b>",
        f"Время: <b>{ts_str} UTC</b>",
    ]
    if publish_text:
        preview_lines.append(
            f"\nТекст публикации:\n<i>{html.escape(publish_text[:300])}</i>"
        )
    if links:
        preview_lines.append(f"\nКаналов: <b>{len(links)}</b>")

    # Capacity plan preview
    try:
        from services.capacity_planner import plan_operation

        op_map = {
            "bulk_join": "join",
            "bulk_leave": "leave",
            "mass_publish": "post",
            "bulk_bot_edit": "edit",
        }
        cap_op = op_map.get(op_type, op_type)
        total_items = len(links) if links else 20
        plan = await plan_operation(pool, message.from_user.id, cap_op, total_items)
        preview_lines.append(
            f"\n⏱️ Ожидаемое время: ~<b>{plan.estimated_minutes:.0f} мин</b> "
            f"| Риск: {'🟢' if plan.risk_level == 'low' else '🟡' if plan.risk_level == 'medium' else '🔴'}"
        )
        if plan.warnings:
            for w in plan.warnings[:2]:
                preview_lines.append(f"⚠️ {w}")
    except Exception:
        log_exc_swallow(
            log, "Не удалось рассчитать план загрузки через capacity_planner"
        )

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Запланировать", callback_data=BmCb(action="plan_confirm"))
    kb.button(text="❌ Отмена", callback_data=BmCb(action="op_planner"))
    kb.adjust(2)
    await message.answer(
        "\n".join(preview_lines),
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(BmCb.filter(F.action == "plan_confirm"))
async def cb_plan_confirm(
    callback: CallbackQuery,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:
    sd = await state.get_data()
    op_type = sd.get("op_type", "")
    publish_text = sd.get("publish_text", "")
    scheduled_for_iso = sd.get("scheduled_for_iso", "")

    if not op_type or not scheduled_for_iso:
        await callback.answer("Сессия устарела. Начните заново.", show_alert=True)
        await state.clear()
        return

    try:
        scheduled_for = datetime.fromisoformat(scheduled_for_iso)
    except ValueError:
        await callback.answer("Ошибка времени. Начните заново.", show_alert=True)
        await state.clear()
        return

    links = sd.get("links", [])
    params: dict = {"source": "planner"}
    if publish_text:
        params["text"] = publish_text
    if links:
        params["links"] = links
        params["channels"] = links  # used by bulk_leave executor

    try:
        op_id = await operation_bus.submit(
            pool,
            callback.from_user.id,
            op_type,
            params,
            scheduled_for=scheduled_for.isoformat(),
        )
    except Exception as e:
        log.error("plan_confirm insert error: %s", e)
        await state.clear()
        await callback.answer(
            "Ошибка при создании задачи. Попробуйте снова.", show_alert=True
        )
        return
    await safe_answer(callback)

    await state.clear()
    label = _OP_TYPE_LABELS.get(op_type, op_type)
    ts_str = scheduled_for.strftime("%d.%m.%Y %H:%M")
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Планировщик", callback_data=BmCb(action="op_planner"))
    kb.button(text="◀️ Операции", callback_data=BmCb(action="operations"))
    kb.adjust(1)
    await callback.message.answer(
        f"✅ <b>Операция #{op_id} запланирована!</b>\n\n"
        f"Тип: {label}\n"
        f"Время: <b>{ts_str} UTC</b>\n\n"
        f"Система запустит её автоматически.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


def _obus_cancellable() -> tuple:
    """Из каких состояний дверь отмены гасит операцию — для предпроверки
    карточки. Раньше карточка знала свой список и отказывала приостановленной
    операции, хотя дверь её отменила бы."""
    from services import operation_bus as _obus

    return tuple(_obus.CANCELLABLE)


@router.callback_query(BmCb.filter(F.action == "plan_cancel"))
async def cb_plan_cancel(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
    state: FSMContext,
) -> None:
    try:
        op_id = int(callback_data.sub or "0")
    except (ValueError, TypeError):
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return

    uid = callback.from_user.id
    try:
        from services import operation_bus as _obus

        # Любое нетерминальное состояние: запланированную операцию владелец мог
        # успеть приостановить, и узкий набор оставлял её живой после отмены.
        updated = await _obus.cancel(pool, op_id, uid)
    except Exception:
        updated = None
    if updated:
        await callback.answer(f"✅ Операция #{op_id} отменена", show_alert=True)
    else:
        await callback.answer("Операция не найдена или уже выполнена", show_alert=True)

    await _show_planner_menu(callback, pool, state)


# ── Capacity Planner Dashboard ────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "capacity"))
async def cb_capacity(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await safe_answer(callback)
        await _edit(
            callback,
            locked_text("Прогноз нагрузки", "starter"),
            subscription_locked_markup(
                "starter", back_callback=BmCb(action="operations")
            ),
        )
        return
    await safe_answer(callback)

    from services.capacity_planner import plan_operation
    from services.geo_router import get_geo_distribution

    uid = callback.from_user.id
    lines = ["<b>📈 Прогноз нагрузки</b>\n"]

    # Гео-распределение аккаунтов
    try:
        geo = await get_geo_distribution(pool, uid)
        if geo:
            lines.append("🌍 <b>Аккаунты по регионам:</b>")
            for country, cnt in list(geo.items())[:6]:
                flag = "🏳️" if country == "UNKNOWN" else "📍"
                lines.append(f"{flag} {country}: <b>{cnt}</b>")
            lines.append("")
    except Exception:
        log_exc_swallow(log, "Не удалось получить гео-распределение аккаунтов")

    # Прогнозы для типичных операций
    scenarios = [
        ("join", 50, "Вступить в 50 каналов"),
        ("post", 100, "Публикация в 100 каналов"),
        ("dm", 200, "200 DM-сообщений"),
    ]
    lines.append("⏱️ <b>Оценочное время операций:</b>")
    for op_type, count, label in scenarios:
        try:
            plan = await plan_operation(pool, uid, op_type, count)
            risk_icon = (
                "🟢"
                if plan.risk_level == "low"
                else "🟡"
                if plan.risk_level == "medium"
                else "🔴"
            )
            mins = plan.estimated_minutes
            time_str = f"{mins:.0f} мин" if mins < 60 else f"{mins / 60:.1f} ч"
            lines.append(
                f"{risk_icon} {label}: ~<b>{time_str}</b> ({plan.account_count} акк.)"
            )
        except Exception:
            log_exc_swallow(log, "Не удалось рассчитать прогноз для %s", label)
            lines.append(f"• {label}: н/д")

    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад к операциям", callback_data=BmCb(action="operations"))
    kb.adjust(1)
    await _edit(callback, "\n".join(lines), kb.as_markup())


# ── Report helpers ─────────────────────────────────────────────────────────────


def _analyze_error(error_msg: str) -> dict:
    """Analyze operation error and return cause + recommendation.

    Answers "Why?" and "What to do next?" framework questions.
    """
    msg = (error_msg or "").lower()
    result = {"cause": "", "recommendation": ""}

    if "все аккаунты заняты другой операцией" in msg:
        return {
            "cause": "Исполнитель не получил свободный аккаунт",
            "recommendation": "Не создавайте копию операции. Проверьте активные операции и журнал.",
        }

    # Flood / rate limit
    if "flood" in msg or "flood_wait" in msg or "too many" in msg:
        result["cause"] = "Превышен лимит запросов Telegram (FloodWait)"
        result["recommendation"] = (
            "Дождитесь окончания тайм-аута (обычно 5–15 минут). "
            "Уменьшите темп операций в настройках, увеличьте задержки между действиями."
        )
        return result

    # Auth / session
    if any(w in msg for w in ("auth", "unauthorized", "session", "key", "token")):
        result["cause"] = "Проблема с авторизацией аккаунта или бота"
        result["recommendation"] = (
            "Проверьте аккаунт в разделе 🏗 Активы & Сети → 📱 TG-аккаунты. "
            "Возможно, сессия истекла — используйте кнопку «Переподключить»."
        )
        return result

    # Permissions
    if any(
        w in msg
        for w in ("admin", "permission", "forbidden", "not enough rights", "chat_admin")
    ):
        result["cause"] = "Недостаточно прав для выполнения действия"
        result["recommendation"] = (
            "Убедитесь, что аккаунт/бот имеет права администратора в целевом канале/группе. "
            "Проверьте права: публикация сообщений, управление каналом."
        )
        return result

    # Network
    if any(w in msg for w in ("timeout", "connection", "network", "timed out")):
        result["cause"] = "Сетевая ошибка или тайм-аут соединения"
        result["recommendation"] = (
            "Операция будет автоматически повторена. Если ошибка повторяется — "
            "проверьте подключение прокси или интернет-соединение."
        )
        return result

    # Channel/chat not found
    if any(w in msg for w in ("not found", "not exist", "invalid", "no such")):
        result["cause"] = "Целевой канал/чат/бот не найден"
        result["recommendation"] = (
            "Проверьте правильность юзернейма или ID. "
            "Возможно, канал был удалён или переименован."
        )
        return result

    # Peer flood (spam-like behavior)
    if "peer" in msg and ("flood" in msg or "spam" in msg):
        result["cause"] = "Telegram ограничил операции с этим контактом (флуд-ограничение по контактам)"
        result["recommendation"] = (
            "Сделайте паузу 12–24 часа. Аккаунт временно ограничен для этого получателя. "
            "Не пытайтесь повторить операцию немедленно."
        )
        return result

    # Default — unknown
    result["cause"] = "Не удалось определить точную причину"
    result["recommendation"] = (
        "Проверьте логи операции (CSV-экспорт), состояние аккаунтов в разделе «❤️ Здоровье акк.». "
        "При повторении ошибки — попробуйте с другими аккаунтами или в другое время."
    )
    return result


# ── Operation Reports ─────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "op_reports"))
async def cb_op_reports(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await safe_answer(callback)
        await _edit(
            callback,
            locked_text("Отчёты по операциям", "starter"),
            subscription_locked_markup(
                "starter", back_callback=BmCb(action="operations")
            ),
        )
        return
    await safe_answer(callback)
    page = callback_data.page
    limit = 8
    offset = page * limit
    user_id = callback.from_user.id

    try:
        ops = await pool.fetch(
            "SELECT id, op_type, status, total_items, done_items, created_at, finished_at "
            "FROM operation_queue WHERE owner_id=$1 "
            "ORDER BY created_at DESC, id DESC LIMIT $2 OFFSET $3",
            user_id,
            limit,
            offset,
        )
    except Exception:
        ops = []
    try:
        total = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1", user_id
            )
            or 0
        )
    except Exception:
        total = 0

    if not ops and page == 0:
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=BmCb(action="operations"))
        await _edit(
            callback,
            "<b>📊 Отчёты по операциям</b>\n\nОпераций ещё не выполнялось.",
            kb.as_markup(),
        )
        return

    # Summary stats for page 0
    summary_line = ""
    if page == 0:
        try:
            stats = await pool.fetchrow(
                # 'partial' считается отдельно и обязательно. Это терминальное
                # состояние недоведённой работы, и им закрывается всё, что
                # оборвалось на половине: не дождалась аккаунтов, исчерпала
                # бюджет перезапусков, зависла, упала до старта. Пока в запросе
                # были только 'done' и 'failed', такие операции не попадали НИ В
                # ОДИН счётчик — просто исчезали из статистики владельца, а доля
                # успеха считалась по тому, что осталось, и завышала её.
                """SELECT
                       COUNT(*) FILTER (WHERE status='done')      AS done_cnt,
                       COUNT(*) FILTER (WHERE status='partial')   AS partial_cnt,
                       COUNT(*) FILTER (WHERE status='failed')    AS failed_cnt,
                       COUNT(*) FILTER (WHERE status='running')   AS running_cnt,
                       ROUND(AVG(
                           EXTRACT(EPOCH FROM (finished_at - started_at))
                       ) FILTER (WHERE status IN ('done', 'partial')
                                   AND finished_at IS NOT NULL
                                   AND started_at IS NOT NULL)
                       )::int AS avg_secs
                   FROM operation_queue WHERE owner_id=$1""",
                user_id,
            )
            if stats:
                done_c = stats["done_cnt"] or 0
                part_c = stats["partial_cnt"] or 0
                fail_c = stats["failed_cnt"] or 0
                run_c = stats["running_cnt"] or 0
                avg_s = stats["avg_secs"]
                # Доля — от ВСЕХ закрытых операций, включая недоведённые. Иначе
                # она двигалась от того, как работа разложилась по статусам, а не
                # от того, насколько хорошо прошла.
                _closed = done_c + part_c + fail_c
                success_rate = round(done_c / _closed * 100) if _closed else 0
                avg_str = f"{avg_s // 60}м {avg_s % 60}с" if avg_s else "—"
                # Visual success bar (10 chars)
                sr_filled = round(success_rate / 10)
                sr_bar = "█" * sr_filled + "░" * (10 - sr_filled)
                summary_line = (
                    f"\n✅ {done_c} завершено"
                    + (f"  {_ost.icon('partial')} {part_c} частично"
                       if part_c else "")
                    + f"  ❌ {fail_c} ошибок"
                    + (f"  🔄 {run_c} активно" if run_c else "")
                    + f"\n<b>📈 Доведено до конца: [{sr_bar}] {success_rate}%</b>"
                    + f"  ⏱ в среднем {avg_str}\n"
                )
        except Exception:
            log_exc_swallow(
                log, "Не удалось получить статистику операций из operation_queue"
            )

    def _op_progress_bar(done: int, total: int, width: int = 6) -> str:
        if not total:
            return ""
        pct = min(done / total, 1.0)
        filled = round(pct * width)
        bar = "█" * filled + "░" * (width - filled)
        return f"[{bar}] {round(pct * 100)}%"

    # Иконки статусов — из services/op_status, а не своей картой: три местные
    # копии в этом файле не знали про 'partial', 'paused' и 'waiting_approval',
    # и каждый такой статус рисовался знаком вопроса. А 'partial' стал обычным
    # делом: им закрывается операция, оборвавшаяся на половине работы (нехватка
    # аккаунтов, исчерпанные перезапуски, сбой до старта, зависший прогон).
    kb = InlineKeyboardBuilder()
    lines = []
    for op in ops:
        status = op["status"]
        emoji = _ost.icon(status)
        dt = op["created_at"].strftime("%d.%m %H:%M")
        otype = html.escape(_op_name(op["op_type"]))
        total_i = op["total_items"] or 0
        done_i = op["done_items"] or 0
        duration = ""
        if op["finished_at"] and op["created_at"]:
            secs = int((op["finished_at"] - op["created_at"]).total_seconds())
            if secs >= 60:
                duration = f" {secs // 60}м"

        if status == "running" and total_i:
            progress_str = _op_progress_bar(done_i, total_i)
            lines.append(f"{emoji} <code>{dt}</code> {otype} {progress_str}{duration}")
        elif status == "failed":
            lines.append(
                f"{emoji} <code>{dt}</code> <b>{otype}</b> — <i>ошибка</i>{duration}"
            )
        elif total_i:
            lines.append(
                f"{emoji} <code>{dt}</code> {otype} [{done_i}/{total_i}]{duration}"
            )
        else:
            lines.append(f"{emoji} <code>{dt}</code> {otype}{duration}")
        kb.button(
            text=f"🔍 #{op['id']} {otype}",
            callback_data=BmCb(action="op_detail", op_id=op["id"]),
        )

    total_pages = max(1, -(-total // limit))
    legend = "\n<i>✅ завершено · ❌ ошибка · 🚫 отменено (рестарт) · 🔄 выполняется</i>"
    text = (
        f"<b>📊 Отчёты по операциям</b>  стр. {page + 1}/{total_pages}"
        + summary_line
        + ("\n" + "\n".join(lines) if lines else "")
        + legend
    )

    nav_count = 0
    if page > 0:
        kb.button(text="◀️", callback_data=BmCb(action="op_reports", page=page - 1))
        nav_count += 1
    if (page + 1) * limit < total:
        kb.button(text="▶️", callback_data=BmCb(action="op_reports", page=page + 1))
        nav_count += 1
    kb.button(text="◀️ Назад", callback_data=BmCb(action="operations"))
    op_count = len(ops)
    adjustments = [1] * op_count + ([nav_count] if nav_count > 0 else []) + [1]
    kb.adjust(*adjustments)
    await _edit(callback, text, kb.as_markup())


@router.callback_query(BmCb.filter(F.action == "op_detail"))
async def cb_op_detail(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    user_id = callback.from_user.id
    op_id = callback_data.op_id

    try:
        from services import op_status as _ost_reason

        op = await pool.fetchrow(
            "SELECT id, op_type, status, params, result, "
            # Причина по ОБЕИМ колонкам очереди: error_msg — терминальный
            # провал, last_error — почему операция ждёт (флуд-пауза, повторная
            # попытка, рестарт воркера). Читая одну, экран молчит про половину
            # случаев (services/op_status.sql_error_reason).
            f"{_ost_reason.sql_error_reason()} AS error_msg, "
            "total_items, done_items, created_at, started_at, finished_at, "
            "retry_count, max_retries, scheduled_for "
            "FROM operation_queue WHERE id=$1 AND owner_id=$2",
            op_id,
            user_id,
        )
    except Exception:
        op = None
    if not op:
        await callback.answer("Операция не найдена.", show_alert=True)
        return
    await safe_answer(callback)

    _retry_count = op["retry_count"] or 0
    _max_retries = 3 if op["max_retries"] is None else int(op["max_retries"])
    _is_dead_letter = (
        op["status"] == "failed"
        and _max_retries > 0
        and _retry_count >= _max_retries
    )

    # Иконки статусов — из services/op_status, а не своей картой: три местные
    # копии в этом файле не знали про 'partial', 'paused' и 'waiting_approval',
    # и каждый такой статус рисовался знаком вопроса. А 'partial' стал обычным
    # делом: им закрывается операция, оборвавшаяся на половине работы (нехватка
    # аккаунтов, исчерпанные перезапуски, сбой до старта, зависший прогон).
    emoji = "☠️" if _is_dead_letter else _ost.icon(op["status"])
    dt_created = op["created_at"].strftime("%d.%m.%Y %H:%M")
    dt_finished = (
        op["finished_at"].strftime("%d.%m.%Y %H:%M") if op["finished_at"] else "—"
    )

    # The first launch and the current claim are different clocks: requeues
    # replace started_at, but never reset created_at.
    import datetime as _dt_top

    now = _dt_top.datetime.now(_dt_top.timezone.utc)

    def elapsed_since(start, end):
        secs = max(0, int((end - start).total_seconds()))
        hours, rem = divmod(secs, 3600)
        mins, secs = divmod(rem, 60)
        return f"{hours} ч {mins} мин" if hours else f"{mins} мин {secs} с" if mins else f"{secs} с"

    total_elapsed = elapsed_since(op["created_at"], op["finished_at"] or now)
    attempt_elapsed = (elapsed_since(op["started_at"], now)
                       if op["status"] == _ost.RUNNING and op["started_at"] else "")
    _status_label = _ost.label(op["status"])
    if _is_dead_letter:
        _status_label = f"завершилась с ошибкой (все {_retry_count}/{_max_retries} попыток исчерпаны)"
    elif op["status"] == "failed" and _retry_count > 0:
        _status_label = f"завершилась с ошибкой (попытка {_retry_count}/{_max_retries})"

    lines = [
        f"<b>📋 Операция #{op_id}</b>\n",
        f"Тип: <code>{html.escape(op['op_type'])}</code>",
        f"Статус: {emoji} {_status_label}",
        f"Создана: <code>{dt_created} UTC</code>",
        f"Завершена: <code>{dt_finished + ' UTC' if op['finished_at'] else dt_finished}</code>",
        f"С постановки (с ожиданием): <b>{total_elapsed}</b>",
    ]
    if attempt_elapsed:
        lines.append(f"Текущая попытка: {attempt_elapsed}")
    if op["total_items"]:
        total = op["total_items"]
        done = op["done_items"] or 0
        if op["op_type"] == "global_presence_channel":
            lines.append(f"Учтено целей: {done}/{total}. Счётчик может включать прошлые попытки.")
        else:
            pct = round(100 * done / total) if total else 0
            bar = _format_progress_bar(done, total)
            lines.append(f"Обработано целей: [{bar}] {done}/{total} ({pct}%)")

    queued = op["status"] in {_ost.PENDING, _ost.SCHEDULED}
    scheduled = op["scheduled_for"]
    if queued and scheduled and scheduled > _dt_top.datetime.now(_dt_top.timezone.utc):
        lines.append(f"Следующая проверка: не раньше {scheduled:%d.%m.%Y %H:%M} UTC")

    if op["error_msg"]:
        if queued:
            lines.append(
                f"\n⏳ <b>Причина ожидания:</b>\n<code>{html.escape(op['error_msg'][:300])}</code>"
            )
        elif _is_dead_letter:
            lines.append(
                f"\n☠️ <b>Постоянная ошибка ({_retry_count}/{_max_retries} попыток):</b>\n"
                f"<code>{html.escape(op['error_msg'][:400])}</code>"
            )
        else:
            lines.append(
                f"\n❌ <b>Ошибка:</b>\n<code>{html.escape(op['error_msg'][:300])}</code>"
            )
        # Root cause analysis and recommendations
        analysis = _analyze_error(op["error_msg"])
        if analysis["cause"]:
            lines.append(f"\n🔍 <b>Причина:</b> {analysis['cause']}")
        if analysis["recommendation"]:
            lines.append(f"💡 <b>Что делать:</b> {analysis['recommendation']}")
        if _is_dead_letter:
            lines.append(
                "\n⚡ <b>Действие:</b> Устраните проблему (проверьте аккаунты, прокси, "
                "права доступа), затем нажмите «Перезапустить»."
            )

    if op["result"]:
        import json as _json

        try:
            res = (
                op["result"]
                if isinstance(op["result"], (dict, list))
                else (
                    _json.loads(op["result"]) if isinstance(op["result"], str) else {}
                )
            )
            summary = res.get("summary", "")
            if summary:
                # Иконка — по статусу операции, а не зелёная галочка всегда. На
                # провале и на «частично» карточка писала «✅ Итог: ❌ Не
                # запустилась…»: зелёная галочка над текстом о неудаче. Класс тот
                # же, что у всех правок закрытия операции — отчёт не должен
                # противоречить сам себе.
                lines.append(
                    f"\n{_ost.icon(op['status'])} <b>Итог:</b> "
                    f"{html.escape(summary)}")
            skipped = res.get("skipped_accounts", 0)
            if skipped:
                lines.append(f"⚠️ Пропущено аккаунтов (лимит): {skipped}")
            published_to = res.get("published_to") or []
            if published_to:
                sample = published_to[:8]
                more = len(published_to) - len(sample)
                pub_txt = "\n".join(
                    f"  • {html.escape(str(g)[:50])}" for g in sample
                )
                if more:
                    pub_txt += f"\n  <i>...ещё {more}</i>"
                lines.append(f"\n📢 <b>Опубликовано в:</b>\n{pub_txt}")
            failed_links = res.get("failed_links") or res.get("failed_channels") or []
            if failed_links:
                sample = failed_links[:5]
                more = len(failed_links) - len(sample)
                links_txt = "\n".join(
                    f"  • <code>{html.escape(str(l)[:60])}</code>" for l in sample
                )
                if more:
                    links_txt += f"\n  <i>...ещё {more}</i>"
                lines.append(
                    f"\n❌ <b>Не удалось ({len(failed_links)}):</b>\n{links_txt}"
                )
        except Exception:
            log_exc_swallow(log, "Не удалось распарсить result JSON операции")

    # Last 5 steps from operation_log
    try:
        steps = await pool.fetch(
            "SELECT step_num, target, status, message FROM operation_log "
            "WHERE op_id=$1 AND EXISTS (SELECT 1 FROM operation_queue "
            "WHERE id=$1 AND owner_id=$2) ORDER BY step_num DESC LIMIT 5",
            op_id, user_id,
        )
    except Exception:
        steps = []
    if steps:
        lines.append("\n<b>Последние шаги:</b>")
        for s in reversed(steps):
            st_emoji = "✅" if s["status"] == "ok" else "❌"
            raw_target = s["target"] or ""
            # Geo stores "city → title"; a 30-character silent prefix can
            # collapse distinct titles into the same visible label.
            target_limit = 96
            tgt = html.escape(raw_target[:target_limit] + ("…" if len(raw_target) > target_limit else ""))
            msg = html.escape((s["message"] or "")[:50])
            lines.append(
                f"  {st_emoji} #{s['step_num']} {tgt}" + (f" — {msg}" if msg else "")
            )

    kb = InlineKeyboardBuilder()
    kb.button(
        text="📥 CSV лог операции", callback_data=BmCb(action="op_csv", op_id=op_id)
    )
    if op["status"] == "failed":
        btn_label = "🔄 Перезапустить операцию" if _is_dead_letter else "🔄 Повторить операцию"
        kb.button(
            text=btn_label,
            callback_data=BmCb(action="op_retry", op_id=op_id),
        )
    if op["status"] in {_ost.RUNNING, _ost.PENDING, _ost.SCHEDULED}:
        kb.button(
            text="🔄 Обновить прогресс",
            callback_data=BmCb(action="op_detail", op_id=op_id),
        )
    if op["status"] == "running":
        kb.button(
            text="🛑 Отменить операцию",
            callback_data=BmCb(action="op_cancel", op_id=op_id),
        )
    if op["status"] == "pending":
        kb.button(
            text="🛑 Отменить операцию",
            callback_data=BmCb(action="op_cancel", op_id=op_id),
        )
    kb.button(text="◀️ Назад к отчётам", callback_data=BmCb(action="op_reports"))
    kb.adjust(1)
    await _edit(callback, "\n".join(lines), kb.as_markup())


@router.callback_query(BmCb.filter(F.action == "op_retry"))
async def cb_op_retry(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    op_id = callback_data.op_id
    user_id = callback.from_user.id

    try:
        from services import op_status as _ost_reason2

        row = await pool.fetchrow(
            "SELECT id, status, op_type, "
            f"{_ost_reason2.sql_error_reason()} AS error_msg "
            "FROM operation_queue WHERE id=$1 AND owner_id=$2",
            op_id,
            user_id,
        )
    except Exception:
        row = None
    if not row:
        await callback.answer("Операция не найдена.", show_alert=True)
        return

    # Повтор идёт через шину. Сброс строки ставил операцию в работу мимо гейта
    # тарифа и предохранителя, а второй UPDATE писал done_items=0 ВООБЩЕ без
    # фильтра статуса — то есть мог обнулить счётчик уже подхваченной операции.
    # Отсечка «только failed» тоже ушла: 'partial' — такая же недоведённая
    # работа, и повторять её нужно в первую очередь.
    from services import operation_bus as _obus_retry

    try:
        res = await _obus_retry.resubmit_one(pool, user_id, op_id)
    except _obus_retry.PlanRequiredError as exc:
        await callback.answer(owner_error(exc, html_escape=False) or "Операция недоступна на вашем тарифе.",
                              show_alert=True)
        return
    except Exception as exc:
        mark_handled_error(f"op_retry update: {exc}")
        await callback.answer(f"Ошибка при перезапуске: {owner_error(exc, html_escape=False)}", show_alert=True)
        return
    if not res.get("ok"):
        await callback.answer(res.get("reason") or "Повторять нечего.",
                              show_alert=True)
        return

    # Write audit trail for manual retry
    try:
        await pool.execute(
            """INSERT INTO operation_audit(owner_id, operation_id, action, result, error_msg)
               VALUES ($1, $2, $3, $4, $5)""",
            user_id,
            op_id,
            row["op_type"] or "unknown",
            "manual_retry",
            f"Пользователь вручную перезапустил операцию → #{res.get('op_id')} "
            f"(предыдущая ошибка: {(row['error_msg'] or '')[:200]})",
        )
    except Exception:
        pass  # Audit write must not block retry

    # Log manual recovery event
    try:
        from services import recovery_engine as _re
        await _re.log_manual_recovery(
            pool,
            owner_id=user_id,
            recovery_type="operation",
            target_type="operation",
            target_id=op_id,
            action="manual_retry",
            severity="info",
            details={"op_type": row["op_type"], "prev_error": (row["error_msg"] or "")[:200]},
            # Повтор ставится как НОВАЯ операция (через шину), поэтому в
            # журнале восстановления должен стоять её номер: иначе след ведёт в
            # старую строку, которая так и осталась недоведённой.
            outcome={"new_status": "pending", "new_op_id": res.get("op_id")},
            status="success",
        )
    except Exception:
        pass  # Recovery log must not block retry

    await callback.answer(
        f"✅ Повтор поставлен в очередь: операция #{res['op_id']}."
        + ("\n\nРасписание повтор не наследует: прежняя серия идёт сама."
           if res.get("dropped_recurrence") else ""),
        show_alert=True,
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Назад к отчётам", callback_data=BmCb(action="op_reports"))
    await _edit(
        callback,
        f"✅ <b>Операция #{op_id}</b> поставлена в очередь повторно.\n\n"
        "Счётчик попыток сброшен — операция получит полный бюджет повторов.\n"
        "Выполнение начнётся в течение 15 секунд.",
        kb.as_markup(),
    )


@router.callback_query(BmCb.filter(F.action == "op_cancel"))
async def cb_op_cancel(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    op_id = callback_data.op_id
    user_id = callback.from_user.id

    try:
        row = await pool.fetchrow(
            "SELECT id, status FROM operation_queue WHERE id=$1 AND owner_id=$2",
            op_id,
            user_id,
        )
    except Exception:
        row = None
    if not row:
        await callback.answer("Операция не найдена.", show_alert=True)
        return
    if row["status"] not in _obus_cancellable():
        await callback.answer(
            f"Нельзя отменить операцию: она {status_label(row['status'])}", show_alert=True
        )
        return

    try:
        from services import operation_bus as _obus

        # Набор состояний теперь в запросе, а не только в прочитанной выше
        # карточке: между чтением статуса и этой записью операция успевает
        # стартовать или завершиться, и запрос без фильтра переписывал её итог.
        await _obus.cancel(pool, op_id, user_id)
    except Exception:
        await callback.answer("⚠️ Не удалось отменить операцию. Попробуйте ещё раз через минуту.", show_alert=True)
        return
    await callback.answer("🛑 Операция отменена", show_alert=False)
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад к отчётам", callback_data=BmCb(action="op_reports"))
    kb.adjust(1)
    await _edit(callback, f"🛑 <b>Операция #{op_id} отменена.</b>", kb.as_markup())


@router.callback_query(BmCb.filter(F.action == "op_csv"))
async def cb_op_csv(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    user_id = callback.from_user.id
    op_id = callback_data.op_id

    try:
        op = await pool.fetchrow(
            "SELECT id, op_type, status, total_items, done_items, created_at "
            "FROM operation_queue WHERE id=$1 AND owner_id=$2",
            op_id,
            user_id,
        )
    except Exception:
        op = None
    if not op:
        await callback.answer("Операция не найдена", show_alert=True)
        return
    await callback.answer("⏳ Генерирую CSV…")

    try:
        steps = await pool.fetch(
            "SELECT step_num, target, status, message FROM operation_log "
            "WHERE op_id=$1 ORDER BY step_num",
            op_id,
        )
    except Exception:
        steps = []

    import io
    from aiogram.types import BufferedInputFile

    buf = io.StringIO()
    writer = safe_csv_writer(buf)
    writer.writerow(["step_num", "target", "status", "message"])
    for s in steps:
        writer.writerow(
            [
                s["step_num"],
                s["target"] or "",
                s["status"] or "",
                s["message"] or "",
            ]
        )

    data = buf.getvalue().encode("utf-8-sig")
    fname = f"op_{op_id}_{op['op_type']}.csv"
    file = BufferedInputFile(data, filename=fname)
    await callback.message.answer_document(
        file,
        caption=(
            f"📋 <b>Лог операции #{op_id}</b>\n"
            f"Тип: {html.escape(op['op_type'])}\n"
            f"Статус: {status_label(op['status'])} | {op['done_items']}/{op['total_items'] or '?'} шагов"
        ),
        parse_mode="HTML",
    )


# ── Schedules (bot picker → ScheduleCb) ──────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "schedules"))
async def cb_schedules(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    bots = await db.get_bots(pool, callback.from_user.id)

    if not bots:
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=BmCb(action="comms"))
        await _edit(
            callback,
            "<b>📅 Расписание рассылок</b>\n\nУ вас нет ботов.\n"
            "Добавьте бота через <b>🏗 Активы & Сети → 🤖 Мои боты</b>.",
            no_bots_kb(back=BmCb(action="comms")),
        )
        return

    kb = InlineKeyboardBuilder()
    _shown = _cap(bots)
    for bot in _shown:
        name = html.escape(
            bot.get("username") or bot.get("first_name") or f"id{bot['bot_id']}"
        )
        kb.button(
            text=f"🤖 @{name}",
            callback_data=ScheduleCb(action="menu", bot_id=bot["bot_id"]),
        )
    _cap_note(kb, bots, _shown, what="bot")
    kb.button(text="◀️ Назад", callback_data=BmCb(action="comms"))
    kb.adjust(1)
    await _edit(
        callback, "<b>📅 Расписание рассылок</b>\n\nВыберите бота:", kb.as_markup()
    )


# ── Notifications ─────────────────────────────────────────────────────────

_NOTIF_SQL: dict[str, str] = {
    "new_user": "new_user = NOT notification_settings.new_user",
    "flood_warning": "flood_warning = NOT notification_settings.flood_warning",
    "position_change": "position_change = NOT notification_settings.position_change",
    "op_complete": "op_complete = NOT notification_settings.op_complete",
    "restriction": "restriction = NOT notification_settings.restriction",
    "leads": "leads = NOT notification_settings.leads",
    "reports": "reports = NOT notification_settings.reports",
    "advice": "advice = NOT notification_settings.advice",
    "digest_only": "digest_only = NOT notification_settings.digest_only",
}

_NOTIF_LABELS = {
    "new_user": "Новый пользователь",
    "flood_warning": "Флуд-предупреждения",
    "position_change": "Изменение позиций",
    "op_complete": "Завершение операций",
    "restriction": "Ограничения аккаунтов",
    "leads": "Лиды и заявки",
    "reports": "Ежедневные отчёты",
    "advice": "Советы и напоминания",
}


def _notif_on(row, field: str, default: bool = True) -> bool:
    """Значение тумблера; колонки нет (миграция не накатилась) — значение по умолчанию."""
    try:
        v = row[field]
    except (KeyError, TypeError):
        return default
    return default if v is None else bool(v)


def _notif_label(field: str) -> str:
    """Подпись с уровнем: ⚡ — «нужно действие», приходит сразу и ночью."""
    from services.quiet_hours import level_of
    mark = " ⚡" if level_of(field) == "action" else ""
    return _NOTIF_LABELS[field] + mark


async def _get_or_create_notif(
    pool: asyncpg.Pool, user_id: int
) -> asyncpg.Record | None:
    try:
        await pool.execute(
            "INSERT INTO notification_settings(user_id) VALUES($1) ON CONFLICT DO NOTHING",
            user_id,
        )
        return await pool.fetchrow(
            "SELECT * FROM notification_settings WHERE user_id=$1", user_id
        )
    except Exception:
        return None


def _notif_kb(row: asyncpg.Record, *, origin: int = 0) -> object:
    # Origin travels in this message's buttons, not per-user FSM. Buttons on
    # old messages (and unrecognised values) return to the safe root menu.
    origin = NOTIFY_SETTINGS_ORIGIN if origin == NOTIFY_SETTINGS_ORIGIN else 0
    kb = InlineKeyboardBuilder()
    kb.button(text="📡 Куда приходят новые пользователи",
              callback_data=BmCb(action="notify_destinations", page=origin))
    for field in _NOTIF_LABELS:
        icon = "✅" if _notif_on(row, field) else "❌"
        kb.button(
            text=f"{icon} {_notif_label(field)}",
            callback_data=BmCb(action="notif_toggle", sub=field, page=origin),
        )
    digest = _notif_on(row, "digest_only", False)
    kb.button(
        text=("🗞 Несрочное: одной сводкой в день" if digest
              else "🗞 Несрочное: сразу"),
        callback_data=BmCb(action="notif_toggle", sub="digest_only", page=origin),
    )
    q = _quiet_of(row)
    if q:
        from services.quiet_hours import window_label
        kb.button(
            text=("🌙 Тихие часы: " + window_label(q["start"], q["end"])) if q["on"]
            else "🌙 Тихие часы: выкл",
            callback_data=BmCb(action="notif_quiet", sub="toggle", page=origin),
        )
        if q["on"]:
            for a, b in ((22, 8), (23, 8), (0, 9)):
                mark = "• " if (a, b) == (q["start"], q["end"]) else ""
                kb.button(text=f"{mark}{a:02d}–{b:02d}",
                          callback_data=BmCb(action="notif_quiet", sub=f"{a}-{b}", page=origin))
    back = "settings" if origin == NOTIFY_SETTINGS_ORIGIN else "main"
    kb.button(text="◀️ Назад", callback_data=BmCb(action=back))
    n = len(_NOTIF_LABELS) + 2 + (1 if q else 0)
    kb.adjust(*([1] * n), *([3] if q and q["on"] else []), 1)
    return kb.as_markup()


def _quiet_of(row) -> dict | None:
    """Тихие часы из строки настроек; None — колонок ещё нет (миграция v291)."""
    try:
        return {"on": bool(row["quiet_enabled"]), "start": int(row["quiet_start"]),
                "end": int(row["quiet_end"])}
    except (KeyError, TypeError, ValueError):
        return None


def _notif_text(row: asyncpg.Record) -> str:
    lines = ["<b>🔔 Настройки уведомлений</b>\n"]
    for field in _NOTIF_LABELS:
        icon = "✅" if _notif_on(row, field) else "❌"
        lines.append(f"{icon} {_notif_label(field)}")
    lines.append("\n⚡ — нужно действие: приходит сразу, даже в тихие часы.")
    if _notif_on(row, "digest_only", False):
        try:
            hour = int(row["digest_hour"])
        except (KeyError, TypeError, ValueError):
            hour = 9
        lines.append(f"🗞 Остальное копится и приходит одной сводкой в {hour:02d}:00.")
    q = _quiet_of(row)
    if q and q["on"]:
        from services.quiet_hours import window_label
        lines.append(f"\n🌙 Тихие часы {window_label(q['start'], q['end'])}: несрочное "
                     "придёт утром одной сводкой, ограничения и флуд — сразу.")
    lines.append("\n<i>Нажмите на пункт, чтобы включить / отключить уведомление.</i>")
    return "\n".join(lines)


@router.callback_query(BmCb.filter(F.action == "notifications"))
async def cb_notifications(
    callback: CallbackQuery, callback_data: BmCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    row = await _get_or_create_notif(pool, callback.from_user.id)
    await _edit(callback, _notif_text(row), _notif_kb(row, origin=callback_data.page))


@router.callback_query(BmCb.filter(F.action == "notif_toggle"))
async def cb_notif_toggle(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    await safe_answer(callback)
    field = callback_data.sub or ""
    toggle_expr = _NOTIF_SQL.get(field)
    if not toggle_expr:
        return

    try:
        await pool.execute(
            f"INSERT INTO notification_settings(user_id) VALUES($1) "
            f"ON CONFLICT(user_id) DO UPDATE SET {toggle_expr}, updated_at=now()",
            callback.from_user.id,
        )
    except Exception:
        log.warning("cb_notif_toggle: не удалось переключить %s", field, exc_info=True)
        await _edit(callback, "❌ Не удалось сохранить настройку. Попробуйте ещё раз.",
                    _notif_kb(await _get_or_create_notif(pool, callback.from_user.id) or {},
                              origin=callback_data.page))
        return
    try:
        row = await pool.fetchrow(
            "SELECT * FROM notification_settings WHERE user_id=$1",
            callback.from_user.id,
        )
    except Exception:
        row = None
    if row is None:
        await _edit(callback, "❌ Не удалось прочитать настройки. Попробуйте ещё раз.",
                    _notif_kb({}, origin=callback_data.page))
        return
    await _edit(callback, _notif_text(row), _notif_kb(row, origin=callback_data.page))


@router.callback_query(BmCb.filter(F.action == "notif_quiet"))
async def cb_notif_quiet(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    """Тихие часы (services/quiet_hours.py): вкл/выкл и выбор окна."""
    from services.quiet_hours import PRESETS

    sub = callback_data.sub or ""
    uid = callback.from_user.id
    try:
        if sub == "toggle":
            await pool.execute(
                "INSERT INTO notification_settings(user_id, quiet_enabled) VALUES($1, TRUE) "
                "ON CONFLICT(user_id) DO UPDATE SET quiet_enabled = NOT "
                "notification_settings.quiet_enabled, updated_at=now()", uid)
        else:
            try:
                a, b = (int(x) for x in sub.split("-", 1))
            except ValueError:
                a = b = -1
            if (a, b) not in PRESETS:
                await safe_answer(callback, "Такого окна нет", show_alert=True)
                return
            await pool.execute(
                "INSERT INTO notification_settings(user_id, quiet_enabled, quiet_start, quiet_end) "
                "VALUES($1, TRUE, $2, $3) ON CONFLICT(user_id) DO UPDATE SET "
                "quiet_enabled=TRUE, quiet_start=$2, quiet_end=$3, updated_at=now()", uid, a, b)
        row = await pool.fetchrow("SELECT * FROM notification_settings WHERE user_id=$1", uid)
    except Exception:
        await safe_answer(callback, "❌ Не получилось сохранить тихие часы", show_alert=True)
        return
    await safe_answer(callback)
    await _edit(callback, _notif_text(row), _notif_kb(row, origin=callback_data.page))


# ── Behavioral Dashboard ──────────────────────────────────────────────────

_BEHAV_VIEWS = {
    "attention": "📊 Топ по вниманию",
    "habit": "🔄 Активные привычки",
    "decay": "📉 Угасающие ресурсы",
    "ecosystem": "🌐 Экосистемные узлы",
    "memory": "🔍 Поисковая память",
    "anomalies": "⚠️ Аномалии",
}


def _behavioral_kb(sub: str = "attention") -> object:
    kb = InlineKeyboardBuilder()
    for key, label in _BEHAV_VIEWS.items():
        marker = "▸ " if key == sub else ""
        kb.button(
            text=f"{marker}{label}", callback_data=BmCb(action="behavioral", sub=key)
        )
    kb.button(text="◀️ Назад", callback_data=BmCb(action="analytics"))
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(BmCb.filter(F.action == "behavioral"))
async def cb_behavioral(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    if not await require_plan(pool, callback.from_user.id, "enterprise"):
        await safe_answer(callback)
        await _edit(
            callback,
            locked_text("Поведенческая аналитика", "enterprise"),
            subscription_locked_markup(
                "enterprise", back_callback=BmCb(action="analytics")
            ),
        )
        return
    await safe_answer(callback)
    sub = callback_data.sub or "attention"
    user_id = callback.from_user.id

    from services import behavioral_engine

    if sub == "anomalies":
        import json as _json

        try:
            rows = await pool.fetch(
                "SELECT entity_type, entity_id, meta, occurred_at "
                "FROM behavioral_events "
                "WHERE owner_id=$1 AND event_type='anomaly' "
                "ORDER BY occurred_at DESC LIMIT 20",
                user_id,
            )
        except Exception:
            rows = []
        if not rows:
            text = "<b>⚠️ Аномалии</b>\n\nАномалий не обнаружено.\n<i>Сканирование каждые 15 минут.</i>"
        else:
            # Resolve entity names for anomaly rows
            _anom_bot_ids = [r["entity_id"] for r in rows if r["entity_type"] == "bot"]
            _anom_chan_ids = [
                r["entity_id"] for r in rows if r["entity_type"] == "channel"
            ]
            _anom_kw_ids = [
                r["entity_id"] for r in rows if r["entity_type"] == "keyword"
            ]
            _anom_names: dict[tuple, str] = {}
            if _anom_bot_ids:
                try:
                    _anom_b_rows = await pool.fetch(
                        "SELECT bot_id, COALESCE(username, first_name, bot_id::text) AS nm FROM managed_bots WHERE bot_id = ANY($1)",
                        _anom_bot_ids,
                    )
                except Exception:
                    _anom_b_rows = []
                for b in _anom_b_rows:
                    _anom_names[("bot", b["bot_id"])] = f"@{b['nm']}"
            if _anom_chan_ids:
                try:
                    _anom_c_rows = await pool.fetch(
                        "SELECT channel_id, COALESCE(username, title, channel_id::text) AS nm FROM managed_channels WHERE channel_id = ANY($1)",
                        _anom_chan_ids,
                    )
                except Exception:
                    _anom_c_rows = []
                for c in _anom_c_rows:
                    _anom_names[("channel", c["channel_id"])] = c["nm"]
            if _anom_kw_ids:
                try:
                    _anom_k_rows = await pool.fetch(
                        "SELECT id, keyword FROM tracked_keywords WHERE id = ANY($1)",
                        _anom_kw_ids,
                    )
                except Exception:
                    _anom_k_rows = []
                for k in _anom_k_rows:
                    _anom_names[("keyword", k["id"])] = k["keyword"]

            _ETYPE_RU = {
                "menu": "Навигация",
                "keyword": "Поиск",
                "bot": "Бот",
                "channel": "Канал",
                "account": "Аккаунт",
            }
            _anom_icon = {
                "decay_spike": "📉",
                "affinity_dropout": "🔍",
                "reentry_burst": "🔁",
                "velocity_spike": "⚡",
                "pattern_deviation": "📊",
                "schedule_deviation": "🕐",
            }

            def _resolve_entity(etype: str, eid: int) -> str:
                nm = _anom_names.get((etype, eid))
                if nm:
                    return html.escape(nm)
                if eid == 0:
                    return _ETYPE_RU.get(etype, etype)
                return f"{_ETYPE_RU.get(etype, etype)} #{eid}"

            lines = ["<b>⚠️ Аномалии поведенческого слоя</b>\n"]
            for r in rows:
                try:
                    raw = r["meta"]
                    meta = (
                        raw
                        if isinstance(raw, (dict, list))
                        else (_json.loads(raw) if isinstance(raw, str) else {})
                    )
                except Exception:
                    log_exc_swallow(log, "Не удалось распарсить meta JSON аномалии")
                    meta = {}
                atype = meta.get("type", "unknown")
                icon = _anom_icon.get(atype, "⚠️")
                ts = (
                    r["occurred_at"].strftime("%d.%m %H:%M")
                    if r["occurred_at"]
                    else "—"
                )
                ename = _resolve_entity(r["entity_type"], r["entity_id"])
                if atype == "decay_spike":
                    dr = meta.get("decay_rate", 0)
                    lines.append(
                        f"{icon} <b>Угасание активности</b> — {ename}\n   Скорость угасания: {dr:.2f} | <i>{ts}</i>"
                    )
                elif atype == "affinity_dropout":
                    kw = html.escape(meta.get("keyword", "?"))
                    days = meta.get("days_absent", 0)
                    lines.append(
                        f"{icon} <b>Заброшенный поиск</b> — «{kw}»\n   {days} дн. без активности | <i>{ts}</i>"
                    )
                elif atype == "reentry_burst":
                    cnt = meta.get("count", 0)
                    lines.append(
                        f"{icon} <b>Всплеск активности</b> — {ename}\n   {cnt} раз за 1 час | <i>{ts}</i>"
                    )
                elif atype == "velocity_spike":
                    ratio = meta.get("ratio", 0)
                    cur = meta.get("current_hour", 0)
                    avg = meta.get("avg_hourly", 0)
                    lines.append(
                        f"{icon} <b>Аномальный темп</b> — {ename}\n   {cur}/ч (норма {avg:.0f}/ч, рост ×{ratio:.1f}) | <i>{ts}</i>"
                    )
                elif atype == "pattern_deviation":
                    subtypes = meta.get("subtypes", [])
                    _sub_labels = {"attention": "внимание", "ecosystem": "экосистема"}
                    sub_str = ", ".join(_sub_labels.get(s, s) for s in subtypes)
                    lines.append(
                        f"{icon} <b>Отклонение паттерна</b> — {ename}\n   {sub_str} | <i>{ts}</i>"
                    )
                elif atype == "schedule_deviation":
                    unusual = meta.get("unusual_hour", "?")
                    normal = meta.get("normal_hours", [])
                    normal_str = ", ".join(f"{h}:00" for h in normal[:4])
                    lines.append(
                        f"{icon} <b>Необычное время</b> — {ename}\n   {unusual}:00 (обычно {normal_str}) | <i>{ts}</i>"
                    )
                else:
                    lines.append(f"{icon} <b>Аномалия</b> — {ename} | <i>{ts}</i>")
            text = "\n".join(lines)
        await _edit(callback, text, _behavioral_kb(sub))
        return

    if sub == "memory":
        rows = await behavioral_engine.get_search_memory(pool, user_id)
        if not rows:
            text = "<b>🔍 Поисковая память</b>\n\nДанных ещё нет."
        else:
            lines = [
                "<b>🔍 Поисковая память</b> — нажмите keyword для истории позиций\n"
            ]
            for r in rows:
                score = int(r["affinity_score"])
                bar = "█" * (score // 20) + "░" * (5 - score // 20)
                lines.append(
                    f"• <b>{html.escape(r['keyword'])}</b> [{bar}] ×{r['search_count']}"
                )
            text = "\n".join(lines)
        # Add clickable keyword buttons (top 8)
        kb2 = InlineKeyboardBuilder()
        for r in (rows or [])[:8]:
            kw = r["keyword"][:40]  # truncate to stay within callback limit
            kb2.button(text=f"🔍 {kw}", callback_data=BmCb(action="mem_kw", sub=kw))
        for key, label in _BEHAV_VIEWS.items():
            marker = "▸ " if key == sub else ""
            kb2.button(
                text=f"{marker}{label}",
                callback_data=BmCb(action="behavioral", sub=key),
            )
        kb2.button(text="◀️ Назад", callback_data=BmCb(action="analytics"))
        kb2.adjust(2, *([1] * (len(_BEHAV_VIEWS) + 1)))
        await _edit(callback, text, kb2.as_markup())
        return
    else:
        score_map = {
            "attention": "attention_score",
            "habit": "habit_score",
            "decay": "decay_rate",
            "ecosystem": "ecosystem_score",
        }
        score_field = score_map.get(sub, "attention_score")

        if sub == "decay":
            try:
                rows = await pool.fetch(
                    "SELECT entity_type, entity_id, decay_rate, updated_at "
                    "FROM entity_behavioral_score "
                    "WHERE owner_id=$1 AND decay_rate > 0.1 "
                    "ORDER BY decay_rate DESC LIMIT 10",
                    user_id,
                )
            except Exception:
                rows = []
            title = "📉 Угасающие ресурсы"
            label = "decay"
        elif sub == "habit":
            try:
                rows = await pool.fetch(
                    "SELECT entity_type, entity_id, habit_score, updated_at "
                    "FROM entity_behavioral_score "
                    "WHERE owner_id=$1 AND habit_score > 0 "
                    "ORDER BY habit_score DESC LIMIT 10",
                    user_id,
                )
            except Exception:
                rows = []
            title = "🔄 Активные привычки"
            label = "habit_score"
        elif sub == "ecosystem":
            try:
                rows = await pool.fetch(
                    "SELECT entity_type, entity_id, ecosystem_score, updated_at "
                    "FROM entity_behavioral_score "
                    "WHERE owner_id=$1 AND ecosystem_score > 0 "
                    "ORDER BY ecosystem_score DESC LIMIT 10",
                    user_id,
                )
            except Exception:
                rows = []
            title = "🌐 Экосистемные узлы"
            label = "ecosystem_score"
        else:
            rows = await behavioral_engine.get_top_entities(pool, user_id, score_field)
            title = "📊 Топ по вниманию"
            label = "attention_score"

        if not rows:
            text = f"<b>{title}</b>\n\nДанных ещё нет. Поведенческие оценки обновляются каждые 15 минут."
        else:
            # Resolve entity names: batch-query bots, channels, keywords
            bot_ids = [r["entity_id"] for r in rows if r["entity_type"] == "bot"]
            chan_ids = [r["entity_id"] for r in rows if r["entity_type"] == "channel"]
            kw_ids = [r["entity_id"] for r in rows if r["entity_type"] == "keyword"]
            names: dict[tuple, str] = {}
            if bot_ids:
                try:
                    bname_rows = await pool.fetch(
                        "SELECT bot_id, COALESCE(username, first_name, bot_id::text) AS nm "
                        "FROM managed_bots WHERE bot_id = ANY($1)",
                        bot_ids,
                    )
                except Exception:
                    bname_rows = []
                for b in bname_rows:
                    names[("bot", b["bot_id"])] = f"@{b['nm']}"
            if chan_ids:
                try:
                    cname_rows = await pool.fetch(
                        "SELECT channel_id, COALESCE(username, title, channel_id::text) AS nm "
                        "FROM managed_channels WHERE channel_id = ANY($1)",
                        chan_ids,
                    )
                except Exception:
                    cname_rows = []
                for c in cname_rows:
                    names[("channel", c["channel_id"])] = c["nm"]
            if kw_ids:
                try:
                    kwname_rows = await pool.fetch(
                        "SELECT id, keyword FROM tracked_keywords WHERE id = ANY($1)",
                        kw_ids,
                    )
                except Exception:
                    kwname_rows = []
                for k in kwname_rows:
                    names[("keyword", k["id"])] = k["keyword"]

            _ETYPE_LABELS = {
                "menu": "📱 Навигация",
                "keyword": "🔍 Поиск",
                "bot": "🤖 Бот",
                "channel": "📡 Канал",
                "account": "👤 Аккаунт",
            }
            lines = [f"<b>{title}</b>\n"]
            for r in rows:
                etype = r["entity_type"]
                eid = r["entity_id"]
                score_val = r.get(label, 0) or 0
                raw_name = names.get((etype, eid))
                if raw_name:
                    entity_name = raw_name
                elif eid == 0:
                    entity_name = _ETYPE_LABELS.get(etype, etype)
                else:
                    entity_name = f"{_ETYPE_LABELS.get(etype, etype)} #{eid}"
                lines.append(f"• {html.escape(entity_name)} — <b>{score_val:.1f}</b>")
            text = "\n".join(lines)

    await _edit(callback, text, _behavioral_kb(sub))


@router.callback_query(BmCb.filter(F.action == "mem_kw"))
async def cb_mem_keyword_drilldown(
    callback: CallbackQuery,
    callback_data: BmCb,
    pool: asyncpg.Pool,
) -> None:
    """Drill-down по keyword: search_memory + behavioral_events + история позиций."""
    if not await require_plan(pool, callback.from_user.id, "enterprise"):
        await safe_answer(callback)
        await _edit(
            callback,
            locked_text("Поведенческая аналитика", "enterprise"),
            subscription_locked_markup(
                "enterprise", back_callback=BmCb(action="behavioral")
            ),
        )
        return
    await safe_answer(callback)
    keyword = callback_data.sub or ""
    user_id = callback.from_user.id

    # Данные из search_memory
    try:
        mem_row = await pool.fetchrow(
            """SELECT search_count, affinity_score, last_searched, first_searched
               FROM search_memory
               WHERE owner_id = $1 AND keyword = $2""",
            user_id,
            keyword,
        )
    except Exception:
        mem_row = None

    # Поведенческие события (последние 10)
    try:
        behav_rows = await pool.fetch(
            """SELECT event_type, occurred_at, meta
               FROM behavioral_events
               WHERE owner_id = $1
                 AND meta::text ILIKE $2
               ORDER BY occurred_at DESC
               LIMIT 10""",
            user_id,
            f"%{keyword}%",
        )
    except Exception:
        behav_rows = []

    # История позиций из search_rankings
    try:
        rank_rows = await pool.fetch(
            """SELECT sr.position, sr.checked_at
               FROM search_rankings sr
               JOIN tracked_keywords tk ON tk.id = sr.keyword_id
               WHERE tk.owner_id = $1 AND tk.keyword = $2
               ORDER BY sr.checked_at DESC
               LIMIT 15""",
            user_id,
            keyword,
        )
    except Exception:
        rank_rows = []

    kb = InlineKeyboardBuilder()
    kb.button(
        text="◀️ Поисковая память", callback_data=BmCb(action="behavioral", sub="memory")
    )
    kb.adjust(1)

    lines = [f"<b>🔍 Keyword: {html.escape(keyword)}</b>\n"]

    # Блок search_memory
    if mem_row:
        total_searches = mem_row["search_count"] or 0
        affinity = int(mem_row["affinity_score"] or 0)
        bar = "█" * (affinity // 20) + "░" * (5 - affinity // 20)
        first_dt = mem_row["first_searched"]
        last_dt = mem_row["last_searched"]
        first_str = first_dt.strftime("%d.%m.%Y") if first_dt else "—"
        last_str = last_dt.strftime("%d.%m.%Y %H:%M") if last_dt else "—"
        lines.append("📊 <b>Статистика поиска:</b>")
        lines.append(f"  Всего поисков: <b>{total_searches}</b>")
        lines.append(f"  Affinity: [{bar}] <b>{affinity}/100</b>")
        lines.append(f"  Первый поиск: <code>{first_str}</code>")
        lines.append(f"  Последний: <code>{last_str}</code>")
    else:
        lines.append("📊 <b>Статистика поиска:</b> данных нет")

    # Тренд позиций
    if rank_rows and len(rank_rows) >= 2:
        latest_pos = rank_rows[0]["position"]
        prev_pos = rank_rows[1]["position"]
        if latest_pos is not None and prev_pos is not None:
            if latest_pos < prev_pos:
                trend = f"↗️ Рост ({prev_pos} → {latest_pos})"
            elif latest_pos > prev_pos:
                trend = f"↘️ Падение ({prev_pos} → {latest_pos})"
            else:
                trend = f"→ Без изменений (#{latest_pos})"
        else:
            trend = "— нет данных"
    elif rank_rows:
        pos = rank_rows[0]["position"]
        trend = f"— только одна точка (#{pos})" if pos else "— нет данных"
    else:
        trend = "— нет данных"

    lines.append(f"\n📈 <b>Тренд:</b> {trend}")

    # История позиций
    if rank_rows:
        lines.append("\n<b>История позиций (последние 15):</b>")
        lines.append("<pre>")
        lines.append(f"{'Дата':<16} {'#':>5}")
        lines.append("─" * 22)
        for r in rank_rows:
            dt = r["checked_at"].strftime("%d.%m %H:%M") if r["checked_at"] else "—"
            pos = str(r["position"]) if r["position"] is not None else "—"
            lines.append(f"{dt:<16} {pos:>5}")
        lines.append("</pre>")
    else:
        lines.append("\n<i>История позиций: нет данных.</i>")

    # Поведенческие события
    if behav_rows:
        lines.append(f"\n<b>Поведенческие события ({len(behav_rows)}):</b>")
        for ev in behav_rows[:5]:
            dt = ev["occurred_at"].strftime("%d.%m %H:%M") if ev["occurred_at"] else "—"
            etype = html.escape(ev["event_type"] or "")
            lines.append(f"  • <code>{dt}</code> {etype}")

    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3900] + "\n<i>...</i>"

    await _edit(callback, text, kb.as_markup())


# ── Topology Map ──────────────────────────────────────────────────────────────


@router.callback_query(BmCb.filter(F.action == "topology"))
async def cb_topology(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """Текстовая карта связей: кластеры → боты → каналы."""
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await safe_answer(callback)
        await _edit(
            callback,
            locked_text("Карта инфраструктуры", "starter"),
            subscription_locked_markup(
                "starter", back_callback=BmCb(action="analytics")
            ),
        )
        return
    await callback.answer("⏳ Строю карту...")
    uid = callback.from_user.id

    try:
        clusters = await pool.fetch(
            "SELECT id, name FROM clusters WHERE owner_id=$1 ORDER BY name LIMIT 10",
            uid,
        )
    except Exception:
        log_exc_swallow(log, "Не удалось загрузить кластеры для карты инфраструктуры")
        clusters = []

    try:
        bots = await pool.fetch(
            """SELECT b.bot_id, b.username, b.first_name, b.cluster,
                      b.swarm_enabled, b.bot_role,
                      COUNT(u.user_id) FILTER (WHERE u.user_id IS NOT NULL) AS user_count
               FROM managed_bots b
               LEFT JOIN bot_users u ON u.bot_id = b.bot_id AND u.is_active = TRUE
               WHERE b.added_by=$1 AND b.is_active=TRUE
               -- bot_id не первичный ключ managed_bots (ключ — id), поэтому
               -- группировки по нему одному Postgres не принимает: запрос падал
               -- всегда, и карта инфраструктуры оставалась без ботов.
               GROUP BY b.bot_id, b.username, b.first_name, b.cluster,
                        b.swarm_enabled, b.bot_role
               ORDER BY user_count DESC LIMIT 30""",
            uid,
        )
    except Exception:
        log_exc_swallow(log, "Не удалось загрузить ботов для карты инфраструктуры")
        bots = []

    try:
        channels = await pool.fetch(
            "SELECT DISTINCT channel_id, title, username FROM managed_channels WHERE owner_id=$1 ORDER BY title LIMIT 20",
            uid,
        )
    except Exception:
        log_exc_swallow(log, "Не удалось загрузить каналы для карты инфраструктуры")
        channels = []

    # Карта строится по первым 30 ботам и 20 каналам, а подпись внизу писала
    # «Итого: 30 ботов · 20 каналов» — то есть у владельца с полусотней ботов
    # называла числом всего парка размер страницы. Берём настоящие счётчики.
    try:
        bots_total = await pool.fetchval(
            "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 AND is_active=TRUE", uid
        ) or 0
    except Exception:
        log_exc_swallow(log, "Не удалось посчитать ботов для карты инфраструктуры")
        bots_total = len(bots)
    try:
        chans_total = await pool.fetchval(
            "SELECT COUNT(DISTINCT channel_id) FROM managed_channels WHERE owner_id=$1", uid
        ) or 0
    except Exception:
        log_exc_swallow(log, "Не удалось посчитать каналы для карты инфраструктуры")
        chans_total = len(channels)

    lines = ["🗺️ <b>Карта инфраструктуры</b>\n"]

    cluster_map: dict[str, list] = {"default": []}
    cluster_names: dict[str, str] = {"default": "🔘 Без кластера"}
    for c in clusters:
        cluster_map[str(c["id"])] = []
        cluster_names[str(c["id"])] = f"🔗 {html.escape(c['name'])}"

    for bot in bots:
        cluster_key = (
            str(bot["cluster"] or "default") if bot.get("cluster") else "default"
        )
        if cluster_key not in cluster_map:
            cluster_map[cluster_key] = []
        cluster_map[cluster_key].append(bot)

    role_icons = {"entry": "🚪", "conversion": "💰", "retention": "🔄", "general": "⚙️"}

    for ck, blist in cluster_map.items():
        if not blist:
            continue
        cname = cluster_names.get(ck, f"Кластер {ck}")
        lines.append(f"\n<b>{cname}</b>")
        for b in blist:
            bname = (
                f"@{b['username']}"
                if b.get("username")
                else (b.get("first_name") or f"id{b['bot_id']}")
            )
            users = int(b.get("user_count") or 0)
            swarm = "🧬" if b.get("swarm_enabled") else "  "
            role_icon = role_icons.get(b.get("bot_role", "general"), "⚙️")
            lines.append(
                f"  {swarm}{role_icon} {html.escape(bname)} ({num_ru(users)} польз.)"
            )

    if channels:
        lines.append("\n<b>📡 Каналы</b>")
        for ch in channels:
            cname = html.escape(
                ch.get("title") or ch.get("username") or str(ch["channel_id"])
            )
            uname = f" @{html.escape(ch['username'])}" if ch.get("username") else ""
            lines.append(f"  📡 {cname}{uname}")

    swarm_shown = len([b for b in bots if b.get("swarm_enabled")])
    hidden = []
    if bots_total > len(bots):
        hidden.append(f"ботов показано {len(bots)} из {bots_total}")
    if chans_total > len(channels):
        hidden.append(f"каналов {len(channels)} из {chans_total}")
    lines.append(
        f"\n<i>Итого: {bots_total} ботов · {chans_total} каналов · "
        f"{swarm_shown} в «Рое» (среди показанных)</i>"
    )
    if hidden:
        lines.append(
            f"<i>На карте помещается не всё: {', '.join(hidden)}. "
            f"Полная карта с поиском — в мини-аппе.</i>"
        )

    topo_text = "\n".join(lines)
    if len(topo_text) > 4000:
        topo_text = topo_text[:3900] + "\n\n<i>... (показаны первые результаты)</i>"

    topo_kb = InlineKeyboardBuilder()
    topo_kb.button(text="🔄 Обновить", callback_data=BmCb(action="topology"))
    topo_kb.button(text="◀️ Назад", callback_data=BmCb(action="analytics"))
    topo_kb.adjust(2)
    await _edit(callback, topo_text, topo_kb.as_markup())


# ── Noop handler (страница / индикатор) ───────────────────────────────────────


@router.callback_query(F.data == "bm:noop")
async def cb_noop(callback: CallbackQuery) -> None:
    """Заглушка для кнопок-индикаторов (страница X/Y) — просто отвечаем без действий."""
    await safe_answer(callback)
