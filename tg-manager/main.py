#!/usr/bin/env python3
"""TG Manager — Telegram bot management platform."""

import asyncio
import sys
import logging
import os
import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import BaseStorage
from aiogram.fsm.storage.memory import MemoryStorage
from services.pg_fsm_storage import PostgresFSMStorage
from aiogram.types import ErrorEvent, CallbackQuery
from config import BOT_TOKEN
from database.db import create_pool
from services.logger import configure_root_logger, get_logger, log_exc_swallow
from services.error_codes import ErrorCode, from_exception, get_user_message
from services.error_reporting import report_error, get_user_error_message
from services.error_monitor import install_error_monitoring
from bot.middlewares.user_activity import UserActivityLogMiddleware
from bot.middlewares.subscription_gate import SubscriptionGateMiddleware, set_gate_enabled, set_gate_channels
from bot.middlewares.latency import LatencyMiddleware
from bot.middlewares.flood_guard import FloodGuardMiddleware
from bot.middlewares.secret_input import SecretInputMiddleware
from bot.middlewares.ban_guard import BanGuardMiddleware
from bot.middlewares.stale_update import StaleUpdateMiddleware
from bot.middlewares.automation_guard import AutomationBotGuard
from bot.utils.button_styles import install_button_style_patch
from bot.utils.outgoing_redaction import install_outgoing_secret_redaction

install_button_style_patch()
# Чистка секретов на ВЫХОДЕ бота. Ставится до создания Bot и до импорта
# обработчиков: в 47 местах текст исключения уходит прямо в сообщение
# пользователю, а исключения прокси и базы несут в тексте логин с паролем.
install_outgoing_secret_redaction()


def _lazy_handler(module_path: str, attr: str = "router"):
    """Lazy import handler router — defers module load until first access."""
    import importlib as _il
    _mod = _il.import_module(module_path)
    return getattr(_mod, attr)


from bot.handlers import start, bots, edit, audience, webhooks, broadcast, bulk
from bot.handlers import share_cards
from bot.handlers import commands as cmd_handler
from bot.handlers import templates as tpl_handler
from bot.handlers import schedule as sch_handler
from bot.handlers import multigeo as multigeo_handler
from bot.handlers import auto_reply as ar_handler
from bot.handlers import stats as stats_handler
from bot.handlers import relay as relay_handler
from bot.handlers import funnels as funnels_handler
from bot.handlers import notes as notes_handler
from bot.handlers import swarm as swarm_handler
from bot.handlers import crm as crm_handler
from bot.handlers import crm_plan as crm_plan_handler
from bot.handlers import crm_presend as crm_presend_handler
from bot.handlers import crm_zero as crm_zero_handler
from bot.handlers import experiments as experiments_handler
from bot.handlers import deeplinks as deeplinks_handler
from bot.handlers import engagement as engagement_handler
from bot.handlers import seo as seo_handler
from bot.handlers import network as network_handler
from bot.handlers import subscription as sub_handler
from bot.handlers import ai_assistant as ai_handler
from bot.handlers import net_broadcast as net_bc_handler
from bot.handlers import network_bulk as net_bulk_handler
from bot.handlers import ranking as ranking_handler
from bot.handlers import accounts as accounts_handler
from bot.handlers import keep_online as keep_online_handler
from bot.handlers import referral as referral_handler
from bot.handlers import channel_ops as channel_ops_handler
from bot.handlers import admin as admin_handler
from bot.handlers import admin_users as admin_users_handler
from bot.handlers import botmother_menu as bm_handler
from bot.handlers import notify_channel_setup as notify_channel_handler
from bot.handlers import lead_actions as lead_actions_handler
from bot.handlers import bot_factory as bot_factory_handler
from bot.handlers import group_factory as group_factory_handler
from bot.handlers import mass_ops as mass_ops_handler
from bot.handlers import asset_templates as asset_tpl_handler
from bot.handlers import channel_factory as chan_factory_handler
from bot.handlers import competitors as competitors_handler
from bot.handlers import mass_publish as mass_pub_handler
from bot.handlers import quick_post as quick_post_handler
from bot.handlers import va_admin as va_admin_handler
from bot.handlers import telegram_radar as telegram_radar_handler
from bot.handlers import op_chain as op_chain_handler
from bot.handlers import global_presence as global_presence_handler
from bot.handlers import gift_transfer as gift_transfer_handler
from bot.handlers import intent_engine as intent_engine_handler
from bot.handlers import health_dashboard as health_handler
from bot.handlers import proxy_manager as proxy_handler
from bot.handlers import cluster_manager as cluster_handler
from bot.handlers import audience_parser as audience_parser_handler
from bot.handlers import keyword_interceptor as keyword_interceptor_handler
from bot.handlers import picker_cap_notice as picker_cap_notice_handler
from bot.handlers import chat_guard as chat_guard_handler
from bot.handlers import organism_nudge as organism_nudge_handler
from bot.handlers import managed_bots as managed_bots_handler
from bot.handlers import agent_address as agent_address_handler
from bot.handlers import account_warmup as account_warmup_handler
from bot.handlers import infra_analytics as infra_analytics_handler
from bot.handlers import boost as boost_handler
from bot.handlers import mass_inviter as mass_inviter_handler
from bot.handlers import profile_setter as profile_setter_handler
from bot.handlers import phone_checker as phone_checker_handler
from bot.handlers import osint_search as osint_search_handler
from bot.handlers import reporter_standalone as reporter_handler
from bot.handlers import abuse_report as abuse_report_handler
from bot.handlers import content_cloner as content_cloner_handler
from bot.handlers import auto_registrar as auto_registrar_handler
from bot.handlers import growth_hub as growth_hub_handler
from bot.handlers import account_cleaner as account_cleaner_handler
from bot.handlers import dm_campaigns as dm_campaigns_handler
from bot.handlers import strike as strike_handler
from bot.handlers import host_server as host_server_handler
from bot.handlers import active_tasks as active_tasks_handler
from bot.handlers import scenarios as scenarios_handler
from bot.handlers import topology as topology_handler
from bot.handlers import presence_pack as presence_pack_handler
from bot.handlers import approval_flow as approval_flow_handler
from bot.handlers import workspaces as workspaces_handler
from bot.handlers import error_report as error_report_handler
from bot.handlers import ecosystems as ecosystems_handler
from bot.handlers import infra_health_center as infra_hc_handler
from bot.handlers import reg_checker as reg_checker_handler
from bot.handlers import promo_platform as promo_handler
from bot.handlers import self_promo as self_promo_handler
from bot.handlers import global_search as global_search_handler
from bot.handlers import ai_commenting as ai_commenting_handler
from bot.handlers import compliance_scan as compliance_scan_handler
from bot.handlers import contacts_hub as contacts_hub_handler
from bot.handlers import business_vault as business_vault_handler
from bot.handlers import fleet_business as fleet_business_handler
from bot.handlers import ghost_hub as ghost_hub_handler
from bot.handlers import content_mesh_hub as content_mesh_handler
from bot.handlers import clone_adapt_hub as clone_adapt_handler
from bot.handlers import auto_funnel_hub as auto_funnel_handler
from bot.handlers import physics_hub as physics_handler
from bot.handlers import graph_hub as graph_handler
from bot.handlers import api_hub as api_handler
from bot.handlers import compliance_hub as compliance_handler
from bot.handlers import ad_intelligence_hub as ad_intel_handler

from bot.handlers import account_shield_hub as account_shield_handler
from bot.handlers import semantic_memory_hub as semantic_memory_handler
from bot.handlers import persona_hub as persona_handler
from bot.handlers import stars_hub as stars_handler
from bot.handlers import audience_dna_hub as audience_dna_handler
from bot.handlers import narrative_hub as narrative_handler
from bot.handlers import nodes_hub as nodes_handler
from bot.handlers import spintax as spintax_handler
from bot.handlers import about as about_handler
from bot.handlers import fleet_pulse as fleet_pulse_handler
from services import bg_tasks
from services.security import main_webhook_secret, outbound_ssl_context
from services import narrative_engine
from services import auto_funnel as auto_funnel_svc
from services import ghost_engine
from services import audience_listener
from services import chat_warmup
from services import content_mesh
from services import physics_engine
from services import graph_engine
from services import scheduler
from services import auto_responder
from services import relay as relay_service
from services import funnel_runner
from services import keyword_watcher
from services import chat_guard_runner
from services import payment_checker
from services import ranking_checker
from services import search_observer
from services import account_monitor
from services import trust_engine
from services import shadowban_monitor
from services import service_supervisor
from services import platform_alert
from services import op_worker
from services import behavioral_engine
from services import account_warmer
from services import account_health
from services import activity_engine
from services import payment_webhook
from services import task_registry
from services import drift_detector
from services import deploy_notifier
from services import infra_memory
from services import infra_copilot
from services import ecosystem_copilot
from services import db_maintenance
from services import recovery_engine
from services import anomaly_detector
from services import ecosystem_brain
from services import activity_logger
from services import promo_scheduler
from services import replica_guard as _rguard_main

configure_root_logger(
    level=logging.DEBUG if os.environ.get("DEBUG") else logging.INFO,
    use_json=os.environ.get("LOG_FORMAT") == "json",
)
log = get_logger(__name__)

# Шифрование трафика флота — нативное, до первого клиента Telethon. Без этого
# обфускация шла на чистом Python (0.4 МБ/с на весь процесс) и каждая загрузка
# медиа замораживала цикл событий. См. services/telethon_crypto.py.
try:
    from services import telethon_crypto as _tg_crypto

    _tg_crypto.install_and_report()
except Exception:
    log_exc_swallow(log, "telethon_crypto: подмена шифрования не встала")


# ── Фоновые задачи: держим на них ссылки ─────────────────────────────────────
# Event loop держит задачу только СЛАБОЙ ссылкой (это прямо оговорено в
# документации asyncio.create_task). Задача, на которую больше никто не
# ссылается, может быть собрана сборщиком мусора ПОСРЕДИ работы — снаружи это
# выглядит как «сервис молча перестал работать», причём без единой строчки в
# логе. Здесь так запускались все ~59 фоновых циклов и, что хуже всего,
# одноразовое возобновление прерванных рассылок: его потеря означает, что
# рассылка, оборванная деплоем, не догонится никогда.
#
# Тот же приём уже применён в op_worker для задач операций (_active_op_tasks) —
# там это записано как «тихая смерть на самом критичном пути».
#
# Второе назначение множества — видимость. Фоновая задача, упавшая с
# исключением, до сих пор не оставляла следа: create_task без обработчика
# прячет ошибку до сборки мусора, и максимум, что получал владелец, —
# «Task exception was never retrieved» в неизвестный момент.
_BG_TASKS: set[asyncio.Task] = set()


def _on_bg_task_done(task: "asyncio.Task") -> None:
    """Снять ссылку и ГРОМКО сообщить, если задача упала или тихо вышла."""
    _BG_TASKS.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except Exception:
        return
    name = task.get_name()
    if exc is not None:
        log.error("Фоновая задача %s упала: %s", name, exc, exc_info=exc)
    else:
        log.info("Фоновая задача %s завершилась", name)



async def _stop_background_loops(timeout: float = 2.5) -> int:
    """Отменить фоновые циклы и дать их уборке отработать ПОКА ПУЛ ЖИВ.

    РАЗРЫВ, который это закрывает. Циклы из `_BG_TASKS` никто не отменял: они
    умирали вместе с процессом, когда `asyncio.run` в конце гасит оставшиеся
    задачи. К этому моменту `pool.close()` в блоке `finally` уже прошёл, то
    есть уборка на отмене выполнялась по ЗАКРЫТОМУ пулу — и падала молча.

    А уборка эта у трёх циклов есть и ровно про деплой:
      * `infra_memory.run_flush_loop` — финальная запись выученной осторожности
        аккаунтов и прокси; интервал 60с, значит на каждом выпуске терялось до
        минуты того, по чему выбираются аккаунты;
      * `pacing_store.run_sync_loop` — последняя запись исходов и состояния
        темпа (интервал 5с), и в её докстринге прямо сказано «чтобы деплой не
        терял исходы и состояние, накопленные за последние секунды»;
      * `payment_webhook.run` — закрытие своего сервера.

    Отмена здесь безопасна: `service_supervisor.supervise` пробрасывает
    `CancelledError` и отменённый сервис НЕ перезапускает («остановка процесса
    — не сбой»).

    ПОЧЕМУ ПОСЛЕ `op_worker.shutdown`, А НЕ ДО. Возврат операций в очередь и
    снятие аренд аккаунтов — самая дорогая часть уборки: без неё флот стоит до
    истечения TTL. Платформа убивает контейнер по своему таймауту, поэтому
    порядок — от самого дорогого к самому дешёвому, а у этого шага своя рамка.

    Возвращает число задач, успевших свернуться (для лога и тестов).
    """
    def notice(emit, message: str, *args) -> None:
        try:
            emit(message, *args)
        except Exception:
            # Не отдаём сбою логгера результат остановки и не бросаем
            # вторичное исключение в следующий этап закрытия.
            pass

    tasks = [t for t in list(_BG_TASKS) if not t.done()]
    if not tasks:
        return 0
    for t in tasks:
        t.cancel()
    try:
        await asyncio.wait(tasks, timeout=max(0.0, float(timeout)))
    except Exception as exc:
        notice(log.warning, "Ожидание остановки фоновых циклов не завершилось штатно (%s)",
               type(exc).__name__)
    stopped = sum(1 for t in tasks if t.done())
    notice(log.info, "Фоновые циклы остановлены: %d из %d успели свернуться",
           stopped, len(tasks))
    return stopped

def _spawn(coro, name: str | None = None) -> "asyncio.Task":
    """Запустить фоновую задачу и УДЕРЖАТЬ на неё ссылку (см. выше)."""
    task = asyncio.create_task(coro, name=name)
    _BG_TASKS.add(task)
    task.add_done_callback(_on_bg_task_done)
    return task


# ── Роль процесса (находка аудита №2) ────────────────────────────────────────
# Один образ — разные процессы. По умолчанию «all»: ровно текущее поведение,
# чтобы включение ролей было ОСОЗНАННЫМ шагом, а не сюрпризом при деплое.
#   all    — бот + HTTP + все фоновые циклы (как сейчас)
#   web    — бот + HTTP, без фоновых циклов
#   worker — только фоновые циклы (операции, флот), без приёма апдейтов
_VALID_ROLES = ("all", "web", "worker")
# ИМЯ С ПРЕФИКСОМ, а не просто ROLE: «ROLE» — слишком общее имя, и если оно уже
# задано в окружении под что-то другое (платформа деплоя, чужой конфиг), все
# фоновые задачи молча выключились бы, а продукт выглядел бы «зависшим».
# Такой сюрприз в проде дороже любого удобства короткого имени.
_ROLE = (os.getenv("INFRAGRAM_ROLE") or "all").strip().lower()
if _ROLE not in _VALID_ROLES:
    log.warning("ROLE=%r неизвестна — работаю как 'all'. Допустимо: %s",
                _ROLE, ", ".join(_VALID_ROLES))
    _ROLE = "all"

# Сервисы, которые при горизонтальном исполнителе идут в КАЖДОМ процессе:
# исполнитель операций и то, что обслуживает память самого процесса (буферы
# записи, обмен темпом флота с базой, реестр задач, пул). Остальные фоновые
# циклы — только у лидера (см. _resilient).
_PER_PROCESS_SERVICES = frozenset({
    "op_worker", "infra_memory", "pacing_store", "activity_logger",
    "task_registry", "pool_monitor",
})


async def _global_error_handler(event: ErrorEvent) -> None:
    """Catch any unhandled exception and show it to the user."""
    exc = event.exception

    # Silently ignore known non-actionable Telegram errors
    exc_str = str(exc).lower()
    if "message is not modified" in exc_str or "not modified" in exc_str:
        return
    # Expired callback queries — user clicked an old button, nothing to do
    if "query is too old" in exc_str or "query_id_invalid" in exc_str or "query id is invalid" in exc_str:
        return

    # Get error code and user message.
    # from_exception — модуль-функция services.error_codes, НЕ метод Enum ErrorCode.
    # Раньше вызывалась как атрибут Enum → AttributeError на второй строке
    # глобального обработчика: юзер не получал ⚠️-ответа, report_error не звался.
    error_code = from_exception(exc)
    user_msg = get_user_message(error_code)
    
    # Get user ID for context
    user_id = None
    update = event.update
    if update.callback_query and update.callback_query.from_user:
        user_id = update.callback_query.from_user.id
    elif update.message and update.message.from_user:
        user_id = update.message.from_user.id
    
    # Report error with context
    report_error(
        exc,
        user_id=user_id,
        extra={"source": "global_error_handler"},
    )
    
    # Апдейт целиком в лог НЕ пишем: в нём текст сообщения, а пользователи шлют
    # боту пароли 2FA, коды входа и строки сессий — маска лога ловит только
    # токены и сессии по форме, пароль и код она не узнает. Достаточно id и типа.
    log.exception("Unhandled error in update id=%s type=%s user=%s (code=%s)",
                  getattr(update, "update_id", None), getattr(update, "event_type", "?"),
                  user_id, error_code.value, exc_info=exc)
    
    try:
        if update.callback_query:
            cb: CallbackQuery = update.callback_query
            try:
                await cb.answer(f"⚠️ {user_msg}", show_alert=True)
            except Exception:
                log_exc_swallow(log, "Failed to answer callback_query on error handler")
            try:
                # Текст исключения пользователю НЕ показываем: в нём бывают
                # SQL, пути, id и куски чужих данных. Подробности — в логе и
                # в отчёте об ошибке (report_error выше), по коду их находит админ.
                await cb.message.answer(
                    f"⚠️ <b>Ошибка [{error_code.value}]</b>\n\n{user_msg}",
                    parse_mode="HTML",
                )
            except Exception:
                log_exc_swallow(log, "Failed to send error message via callback_query")
        elif update.message:
            try:
                # Текст исключения пользователю НЕ показываем: в нём бывают
                # SQL, пути, id и куски чужих данных. Подробности — в логе и
                # в отчёте об ошибке (report_error выше), по коду их находит админ.
                await update.message.answer(
                    f"⚠️ <b>Ошибка [{error_code.value}]</b>\n\n{user_msg}",
                    parse_mode="HTML",
                )
            except Exception:
                log_exc_swallow(log, "Failed to send error message via message")
    except Exception:
        log_exc_swallow(log, "Double-fault in error handler")


_bootstrap_runner = None
# Фаза старта — чтобы «starting» не был молчаливым. Bootstrap-сервер отдаёт её
# текстом: при зависшем деплое сразу видно, ГДЕ застряли (пул/миграции/бот/веб),
# а не безликое "starting". Обновляется по ходу init в main().
_boot_phase = "boot"


def _set_boot_phase(phase: str) -> None:
    global _boot_phase
    _boot_phase = phase
    log.info("boot phase: %s", phase)


BOOT_API_MESSAGE = "Сервис перезапускается — через минуту всё заработает"


def _bootstrap_response(web_mod, path: str):
    """Ответ стартового сервера на один запрос.

    Health-check'у платформы и людям — 200 с текущей фазой (при зависании
    видно, где застряли). А мини-аппу на /api/ — 503 и JSON: раньше и ему
    уходило «starting: …» с кодом 200, мини-апп честно пытался разобрать это
    как данные и показывал владельцу «Ответ сервера не является JSON» на
    каждом экране, пока шёл деплой. 503 + `starting` — сигнал фронту, что это
    перезапуск: он сам повторит запрос, а не сыплет ошибками.
    """
    # Готовность во время старта — честное «не готов»: база ещё мигрирует,
    # обслуживать запросы нечем. Живость (/health и всё прочее) — 200, иначе
    # платформа убьёт деплой посреди долгой миграции.
    if path == "/health/ready":
        return web_mod.json_response(
            {"ok": False, "starting": True, "phase": _boot_phase},
            status=503, headers={"Cache-Control": "no-store"},
        )
    if path.startswith("/api/"):
        return web_mod.json_response(
            {"ok": False, "starting": True, "phase": _boot_phase,
             "error": BOOT_API_MESSAGE},
            status=503,
            headers={"Retry-After": "5", "Cache-Control": "no-store"},
        )
    # Отдаём текущую фазу (не голое "starting") — при зависании видно где.
    return web_mod.Response(text=f"starting: {_boot_phase}", status=200)


async def _start_bootstrap_health_server() -> None:
    """Занять $PORT минимальным health-сервером до тяжёлой инициализации.

    create_pool применяет миграции — на холодной/большой БД это может занять
    десятки секунд; если за это время порт не занят, Railway убивает деплой по
    health-check («Application failed to respond»). Этот сервер отвечает 200 на всё,
    пока идёт инициализация; останавливается перед стартом реального сервера.
    Не переживает рестарт, живёт только на время старта процесса.
    """
    global _bootstrap_runner
    try:
        from aiohttp import web as _web

        _port = int(os.getenv("PORT", os.getenv("WEBHOOK_PORT", "8080")))
        _app = _web.Application()

        async def _ok(_req):
            return _bootstrap_response(_web, _req.path)

        _app.router.add_route("*", "/{tail:.*}", _ok)
        _bootstrap_runner = _web.AppRunner(_app)
        await _bootstrap_runner.setup()
        await _web.TCPSite(_bootstrap_runner, "0.0.0.0", _port).start()
        log.info("bootstrap health server bound on :%d (heavy init in progress)", _port)
    except Exception as e:
        log.warning("bootstrap health server failed to bind: %s", e)
        _bootstrap_runner = None


async def _stop_bootstrap_health_server() -> None:
    """Освободить $PORT перед стартом реального HTTP-сервера."""
    global _bootstrap_runner
    if _bootstrap_runner is not None:
        try:
            await _bootstrap_runner.cleanup()
        except Exception as e:
            log.warning("bootstrap health server cleanup: %s", e)
        _bootstrap_runner = None


_POOL_ATTEMPTS = 6
_POOL_BACKOFF = (2, 5, 10, 20, 30)      # паузы между попытками, сек


def _check_migration_manifest() -> None:
    """Сборка с изменёнными или невписанными миграциями не стартует.

    До подключения к базе и без повторов подключения: ждать тут нечего,
    ошибка в самой сборке (database/migration_manifest.py).
    """
    from config import SCHEMA_CHECKSUMS_CHECK
    from database.migration_manifest import check_shipped_migrations
    check_shipped_migrations(mode=SCHEMA_CHECKSUMS_CHECK)


async def _create_pool_resilient():
    """Подключиться к БД, переживая КОРОТКУЮ её недоступность.

    ЗАЧЕМ. Без повторов кратковременный сбой базы (перезапуск инстанса, смена
    лидера, сетевой блип на деплое) валит процесс сразу. Платформа перезапускает
    его — и он падает снова, потому что база всё ещё поднимается. Секунды таких
    падений исчерпывают restartPolicyMaxRetries=10 из railway.json, после чего
    сервис остаётся ЛЕЖАТЬ до ручного деплоя, хотя база вернулась через минуту.

    Здесь мы тратим на ожидание около полутора минут (порт всё это время держит
    bootstrap health-сервер, health-check платформы проходит). Если база не
    вернулась и за это время — падаем честно: обслуживать запросы всё равно
    нечем, и перезапуск процесса уместен.
    """
    _check_migration_manifest()  # ошибка сборки: отказ сразу, без повторов
    last: Exception | None = None
    for attempt in range(1, _POOL_ATTEMPTS + 1):
        try:
            return await create_pool()
        except Exception as exc:
            last = exc
            if attempt >= _POOL_ATTEMPTS:
                break
            delay = _POOL_BACKOFF[min(attempt - 1, len(_POOL_BACKOFF) - 1)]
            log.error(
                "БД недоступна (%s) — попытка %d/%d, повтор через %dс. "
                "Порт занят health-сервером, перезапуск процесса не тратится.",
                exc, attempt, _POOL_ATTEMPTS, delay,
            )
            await asyncio.sleep(delay)
    log.critical("БД недоступна после %d попыток — выходим: %s", _POOL_ATTEMPTS, last)
    raise last  # type: ignore[misc]


def build_dispatcher(storage: BaseStorage) -> Dispatcher:
    """Собирает Dispatcher: middleware, все роутеры, обработчик ошибок.

    Вынесено из main() ровно ради проверяемости. Сборка диспетчера — единственный
    крупный кусок старта, который ничего не ждёт и ни к чему не подключается: ему
    нужно только FSM-хранилище. При этом ошибка здесь фатальна — процесс падает
    ДО dp.start_polling, платформа рапортует об успешном деплое (контейнер-то
    запустился), а бот не отвечает вообще ни на что.

    Пока этот код жил внутри main(), проверить его не мог ни один тест: тесты
    импортируют модули и вызывают функции, а main() не вызывает никто. Так
    2026-09-04 прод пролежал пять часов из-за одной лишней строки
    include_router — при 4540 зелёных тестах и зелёном CI на каждом коммите.

    Теперь это обычная функция, и tests/test_dispatcher_builds.py её вызывает.
    """
    dp = Dispatcher(storage=storage)
    # Повторный ответ на ту же кнопку Telegram отвергает — человек не видел
    # ни «Нет аккаунтов», ни «Ошибка». Обёртка доставляет его сообщением.
    from bot.utils import callback_answer_once
    callback_answer_once.install()
    activity_log_middleware = UserActivityLogMiddleware()
    gate_middleware = SubscriptionGateMiddleware()
    latency_middleware = LatencyMiddleware()
    # Сообщение, пролежавшее в очереди Telegram дольше срока (долгий простой),
    # отсекаем раньше всех: на вчерашнее «/start» не отвечаем. Свежее,
    # накопленное за минуту деплоя, идёт дальше — см. stale_update.py.
    dp.message.outer_middleware(StaleUpdateMiddleware())
    # Антифлуд — сразу следом: лишний апдейт не должен доходить ни до базы
    # (гейт подписки, журнал активности), ни до обработчиков.
    flood_guard = FloodGuardMiddleware()
    dp.message.outer_middleware(flood_guard)
    dp.callback_query.outer_middleware(flood_guard)
    # Бан владельца закрывает бота (раньше флаг is_banned никто не читал).
    ban_guard = BanGuardMiddleware()
    dp.message.outer_middleware(ban_guard)
    dp.callback_query.outer_middleware(ban_guard)
    dp.inline_query.outer_middleware(ban_guard)
    # Пароли 2FA, коды, строки сессий и токены не остаются в истории чата.
    dp.message.outer_middleware(SecretInputMiddleware())
    dp.message.outer_middleware(gate_middleware)
    dp.callback_query.outer_middleware(gate_middleware)
    dp.message.outer_middleware(activity_log_middleware)
    # Кнопки «Автоматизация» не трогают чужого бота (bot_id из кнопки).
    crm_handler.router.callback_query.outer_middleware(AutomationBotGuard())
    # Учёт участников и активности разделов сообществ Community Builder.
    from bot.handlers.community_society import CommunityActivityMiddleware
    dp.message.outer_middleware(CommunityActivityMiddleware())
    dp.callback_query.outer_middleware(activity_log_middleware)
    dp.message.middleware(latency_middleware)
    dp.callback_query.middleware(latency_middleware)
    from bot.middlewares.owner_zone import OwnerZoneMiddleware
    dp.message.middleware(OwnerZoneMiddleware())
    dp.callback_query.middleware(OwnerZoneMiddleware())

    dp.include_router(notify_channel_handler.router)
    # Пульт «Модератора чатов» в личке: ввод приветствия и стоп-слов держит
    # состояние FSM — рано, чтобы общий текстовый обработчик не перехватил ввод.
    from bot.handlers import chat_guard_remote as chat_guard_remote_handler
    dp.include_router(chat_guard_remote_handler.router)
    # Темы уведомлений: /topics и ссылка «добавить бота» в группу. Рано: /start
    # с параметром topics в группе должен дойти сюда раньше общего /start.
    from bot.handlers import notify_topics_setup as notify_topics_handler
    dp.include_router(notify_topics_handler.router)
    # Быстрые действия по новому пользователю из уведомления. Рано: ввод текста
    # сообщения держит состояние FSM, и общий текстовый обработчик ниже не
    # должен перехватить его раньше.
    dp.include_router(lead_actions_handler.router)
    # Адрес представителя: /agent и решения владельца по заявкам. Рано: держит
    # FSM ввода имени, цен и ответа посетителю.
    dp.include_router(agent_address_handler.router)
    # Магазин «Услуги и поставщики»: pre_checkout и оплата звёздами заказов (payload mp:…).
    from bot.handlers import mp_shop_pay as mp_shop_pay_handler
    dp.include_router(mp_shop_pay_handler.router)
    # CRM через @бот: нажатие «Верно / Не так» и ссылки /start crmhelp, /start crm-<id>.
    # Рано: deep-link /start должен дойти сюда раньше общего /start.
    from bot.handlers import inline_crm as inline_crm_handler
    dp.include_router(inline_crm_handler.router)
    from bot.handlers import sales_group_card as sales_group_card_handler
    dp.include_router(sales_group_card_handler.router)
    from bot.handlers import sales_shop as sales_shop_handler
    dp.include_router(sales_shop_handler.router)
    from bot.handlers import sales_forgotten as sales_forgotten_handler
    dp.include_router(sales_forgotten_handler.router)
    from bot.handlers import pay_check as pay_check_handler
    dp.include_router(pay_check_handler.router)
    from bot.handlers import sales_secret as sales_secret_handler
    dp.include_router(sales_secret_handler.router)
    # Вопрос-приглашение сообщества: ссылка /start cbq_<токен> раньше общего /start.
    from bot.handlers import community_live_handler
    dp.include_router(community_live_handler.guest_router)
    # Куратор знаний ботов-продавцов: шаги ввода (ответ, файл переписки) — рано.
    from bot.handlers import sales_knowledge as sales_knowledge_handler
    dp.include_router(sales_knowledge_handler.router)
    # Проверка продавца пересылкой: /seller и ?start=seller. Держит состояние
    # ожидания пересылки — раньше общих обработчиков текста.
    from bot.handlers import seller_check as seller_check_handler
    dp.include_router(seller_check_handler.router)
    # Покупки из любого чата: гостевые сообщения главного бота.
    from bot.handlers import net_search as net_search_handler
    dp.include_router(net_search_handler.router)
    # Все заказы покупателя у продавцов сети: /myorders и ?start=orders.
    from bot.handlers import buyer_orders as buyer_orders_handler
    dp.include_router(buyer_orders_handler.router)
    # Поручение покупателя: /errand, /errands и ?start=errand. Держит состояние
    # ожидания текста — раньше общих обработчиков текста.
    from bot.handlers import buyer_errand as buyer_errand_handler
    dp.include_router(buyer_errand_handler.router)
    # Общий список покупок семьи: /list, /add и «+ молоко» в группе.
    from bot.handlers import family_list as family_list_handler
    dp.include_router(family_list_handler.router)
    # Каталог по фото полки: /shelf, фото витрины и цены голосом.
    from bot.handlers import shelf_catalog as shelf_catalog_handler
    dp.include_router(shelf_catalog_handler.router)
    # Ответ на чужое предложение: /rival — разбор скриншота конкурента.
    from bot.handlers import rival_offer as rival_offer_handler
    dp.include_router(rival_offer_handler.router)
    # Самые дорогие минуты: очередь ожидающих диалогов по сгорающим деньгам
    # (services/money_queue).
    from bot.handlers import money_queue as money_queue_handler
    dp.include_router(money_queue_handler.router)
    # Подготовленное второе касание: карточки владельцу, отправляет человек
    # (services/second_touch).
    from bot.handlers import second_touch as second_touch_handler
    dp.include_router(second_touch_handler.router)
    # Голос клиента в работу: кнопки карточки с расшифровкой
    # (services/voice_to_work).
    from bot.handlers import voice_to_work as voice_to_work_handler
    dp.include_router(voice_to_work_handler.router)
    # Нагрузка смены: /shift — сколько у кого диалогов (services/shift_load).
    from bot.handlers import shift_load as shift_load_handler
    dp.include_router(shift_load_handler.router)
    # Три ответа под пальцем: кнопки готовых ответов (services/quick_replies).
    from bot.handlers import quick_replies as quick_replies_handler
    dp.include_router(quick_replies_handler.router)
    # Лучшие ответы: /best — ответы, после которых купили (services/best_answers).
    from bot.handlers import best_answers as best_answers_handler
    dp.include_router(best_answers_handler.router)
    # Настройка словами: /rules — правило маршрутизации (services/word_rules).
    from bot.handlers import word_rules as word_rules_handler
    dp.include_router(word_rules_handler.router)
    # Песочница изменений: /sandbox — правка сначала на прошлом (services/sandbox).
    from bot.handlers import sandbox as sandbox_handler
    dp.include_router(sandbox_handler.router)
    # Переезд с другой CRM: /move — выгрузка сделок (services/crm_import).
    from bot.handlers import crm_import as crm_import_handler
    dp.include_router(crm_import_handler.router)
    # Сторож подключений: /links — связи, от которых зависит ответ (services/link_watch).
    from bot.handlers import link_watch as link_watch_handler
    dp.include_router(link_watch_handler.router)
    # Журнал доступа к клиенту: /access — кто открывал карточки
    # (services/client_access_log).
    from bot.handlers import client_access_log as client_access_handler
    dp.include_router(client_access_handler.router)
    # Сторож от увода клиентов: /leaks — чужие контакты в ответах
    # (services/leak_guard).
    from bot.handlers import leak_guard as leak_guard_handler
    dp.include_router(leak_guard_handler.router)
    # Карта потерь по часам: /hours — где неделя теряет заказы
    # (services/hour_map).
    from bot.handlers import hour_map as hour_map_handler
    dp.include_router(hour_map_handler.router)
    # Смена по прогнозу: /plan — расписание смен из прогноза диалогов
    # (services/shift_plan).
    from bot.handlers import shift_plan as shift_plan_handler
    dp.include_router(shift_plan_handler.router)
    # Цена ошибки ИИ: /aicost — что стоила бы пойманная ошибка (services/ai_cost).
    from bot.handlers import ai_cost as ai_cost_handler
    dp.include_router(ai_cost_handler.router)
    # Цена живого покупателя: /buyer — цепочка по ссылкам кампаний
    # (services/live_buyer).
    from bot.handlers import live_buyer as live_buyer_handler
    dp.include_router(live_buyer_handler.router)
    # Вердикт по источнику: /verdict — доливать или остановить
    # (services/source_verdict).
    from bot.handlers import source_verdict as source_verdict_handler
    dp.include_router(source_verdict_handler.router)
    # Продажи обратно в рекламу: /adpost — отчёт рекламщику
    # (services/ad_conversions).
    from bot.handlers import ad_conversions as ad_conversions_handler
    dp.include_router(ad_conversions_handler.router)
    # Реклама из слов покупателей: /adwords — объявления из настоящих фраз
    # (services/ad_words).
    from bot.handlers import ad_words as ad_words_handler
    dp.include_router(ad_words_handler.router)
    # Утренний голос владельца: /morning — спросил голосом, получил цифры
    # (services/owner_voice).
    from bot.handlers import owner_voice as owner_voice_handler
    dp.include_router(owner_voice_handler.router)
    # Личный закупщик покупателя: /buy — обход опубликованных витрин
    # (services/buyer_agent).
    from bot.handlers import buyer_agent as buyer_agent_handler
    dp.include_router(buyer_agent_handler.router)
    # Торговый квартал: /quarter — сосед с товаром, которого нет у вас
    # (services/trade_quarter).
    from bot.handlers import trade_quarter as trade_quarter_handler
    dp.include_router(trade_quarter_handler.router)
    # Оплата авторам за продажу: /authors — кто из авторов принёс продажи
    # (services/author_payouts).
    from bot.handlers import author_payouts as author_payouts_handler
    dp.include_router(author_payouts_handler.router)
    dp.include_router(bm_handler.router)
    dp.include_router(bot_factory_handler.router)
    dp.include_router(group_factory_handler.router)
    dp.include_router(mass_ops_handler.router)
    dp.include_router(asset_tpl_handler.router)
    dp.include_router(chan_factory_handler.router)
    dp.include_router(intent_engine_handler.router)
    dp.include_router(global_presence_handler.router)
    dp.include_router(gift_transfer_handler.router)
    dp.include_router(ecosystems_handler.router)
    dp.include_router(quick_post_handler.router)
    dp.include_router(va_admin_handler.router)
    # Telegram Behavior Radar: решение админа по черновику сводки и /radar.
    dp.include_router(telegram_radar_handler.router)
    dp.include_router(op_chain_handler.router)
    dp.include_router(mass_pub_handler.router)
    dp.include_router(abuse_report_handler.router)
    dp.include_router(competitors_handler.router)
    dp.include_router(sub_handler.router)
    # Ссылка-приглашение в команду продаж (/start team_…) — раньше общего /start.
    from bot.handlers import sales_team as sales_team_handler
    dp.include_router(sales_team_handler.router)
    # Разбор канала по @имени и ссылка на разбор (/start ck_…) — раньше общего /start.
    from bot.handlers import channel_checkup as channel_checkup_handler
    dp.include_router(channel_checkup_handler.router)
    dp.include_router(start.router)
    dp.include_router(share_cards.router)
    dp.include_router(bots.router)
    dp.include_router(edit.router)
    dp.include_router(audience.router)
    dp.include_router(webhooks.router)
    dp.include_router(broadcast.router)
    dp.include_router(cmd_handler.router)
    dp.include_router(tpl_handler.router)
    dp.include_router(sch_handler.router)
    dp.include_router(bulk.router)
    dp.include_router(multigeo_handler.router)
    dp.include_router(ar_handler.router)
    dp.include_router(stats_handler.router)
    dp.include_router(funnels_handler.router)
    dp.include_router(notes_handler.router)
    dp.include_router(swarm_handler.router)
    dp.include_router(crm_handler.router)
    dp.include_router(crm_plan_handler.router)
    dp.include_router(crm_presend_handler.router)
    dp.include_router(crm_zero_handler.router)
    dp.include_router(experiments_handler.router)
    dp.include_router(deeplinks_handler.router)
    dp.include_router(engagement_handler.router)
    dp.include_router(seo_handler.router)
    dp.include_router(network_handler.router)
    dp.include_router(net_bulk_handler.router)
    dp.include_router(net_bc_handler.router)
    dp.include_router(ai_handler.router)
    dp.include_router(ranking_handler.router)
    from bot.handlers import metrics_dashboard as _metrics_dashboard_handler
    dp.include_router(_metrics_dashboard_handler.router)
    # Экономика флота: модуль лежал невлитым в отдельной ветке — код, тесты и
    # хендлер были написаны, но роутер нигде не регистрировался, поэтому раздел
    # просто не существовал для пользователя.
    from bot.handlers import budget_radar as budget_radar_handler
    dp.include_router(budget_radar_handler.router)
    dp.include_router(accounts_handler.router)
    dp.include_router(keep_online_handler.router)
    dp.include_router(referral_handler.router)
    dp.include_router(channel_ops_handler.router)
    dp.include_router(health_handler.router)
    dp.include_router(proxy_handler.router)
    dp.include_router(cluster_handler.router)
    dp.include_router(audience_parser_handler.router)
    dp.include_router(keyword_interceptor_handler.router)
    # Подпись «остальное не поместилось» в срезанных списках выбора — одна на все экраны.
    dp.include_router(picker_cap_notice_handler.router)
    # Модератор чатов — раньше relay (ловит reply) и общих групповых хендлеров,
    # чтобы системные сообщения/команды модерации обрабатывались первыми; когда
    # чат не под охраной, хендлер поднимает SkipHandler и апдейт идёт дальше.
    dp.include_router(chat_guard_handler.router)
    # Кнопки поста «Модератор активирован» (GuardCb wset/wpanel/wrights).
    from bot.handlers import chat_guard_activation as chat_guard_activation_handler
    dp.include_router(chat_guard_activation_handler.router)
    # Community Builder: команды участников в сообществах (/me /find /offer /rep /kb …).
    # После охраны: её групповой обработчик отдаёт апдейт дальше (SkipHandler).
    # Ядро сообщества — раньше общих команд и заявок: чего не обслуживает, отдаёт дальше.
    from bot.handlers import community_core as community_core_handler
    dp.include_router(community_core_handler.router)
    from bot.handlers import community_society as community_society_handler
    dp.include_router(community_society_handler.router)
    # Кнопки-действия под приветствием сообщества («Мой профиль», «Найти…»).
    from bot.handlers import community_welcome_actions as community_welcome_actions_handler
    dp.include_router(community_welcome_actions_handler.router)
    dp.include_router(community_live_handler.router)
    # Заявки на вступление: уведомление владельцу и кнопки «Одобрить/Отклонить»
    # (в том числе для заявок, пришедших подключённым ботам).
    from bot.handlers import join_requests as join_requests_handler
    dp.include_router(join_requests_handler.router)
    dp.include_router(organism_nudge_handler.router)
    # Manager Mode — создание дочерних ботов в один тап (апдейт managed_bot).
    dp.include_router(managed_bots_handler.router)
    dp.include_router(account_warmup_handler.router)
    dp.include_router(infra_analytics_handler.router)
    dp.include_router(account_cleaner_handler.router)
    dp.include_router(topology_handler.router)
    dp.include_router(presence_pack_handler.router)
    dp.include_router(dm_campaigns_handler.router)
    dp.include_router(strike_handler.router)
    dp.include_router(host_server_handler.router)
    dp.include_router(active_tasks_handler.router)
    dp.include_router(scenarios_handler.router)
    dp.include_router(workspaces_handler.router)
    dp.include_router(approval_flow_handler.router)
    dp.include_router(error_report_handler.router)
    dp.include_router(infra_hc_handler.router)
    dp.include_router(reg_checker_handler.router)
    dp.include_router(boost_handler.router)
    dp.include_router(mass_inviter_handler.router)
    dp.include_router(profile_setter_handler.router)
    dp.include_router(phone_checker_handler.router)
    dp.include_router(osint_search_handler.router)
    dp.include_router(reporter_handler.router)
    dp.include_router(content_cloner_handler.router)
    dp.include_router(auto_registrar_handler.router)
    dp.include_router(growth_hub_handler.router)
    dp.include_router(promo_handler.router)
    dp.include_router(self_promo_handler.router)
    dp.include_router(global_search_handler.router)
    dp.include_router(ai_commenting_handler.router)
    dp.include_router(compliance_scan_handler.router)
    dp.include_router(contacts_hub_handler.router)
    # Личка аккаунтов флота через бизнес-бота — их менеджеру продаж; остальное
    # уходит дальше, в «Хранилище». Порядок важен: этот роутер — первым.
    dp.include_router(fleet_business_handler.router)
    dp.include_router(business_vault_handler.router)  # «Хранилище» — business-апдейты
    dp.include_router(ghost_hub_handler.router)
    dp.include_router(content_mesh_handler.router)
    dp.include_router(clone_adapt_handler.router)
    dp.include_router(auto_funnel_handler.router)
    dp.include_router(physics_handler.router)
    dp.include_router(graph_handler.router)
    dp.include_router(api_handler.router)
    dp.include_router(compliance_handler.router)
    dp.include_router(ad_intel_handler.router)

    dp.include_router(account_shield_handler.router)
    dp.include_router(semantic_memory_handler.router)
    dp.include_router(persona_handler.router)
    dp.include_router(stars_handler.router)
    dp.include_router(audience_dna_handler.router)
    dp.include_router(narrative_handler.router)
    dp.include_router(nodes_handler.router)
    dp.include_router(spintax_handler.router)
    dp.include_router(about_handler.router)
    dp.include_router(fleet_pulse_handler.router)
    # Выгрузка и удаление своих данных (152-ФЗ / GDPR): команды, раньше relay.
    from bot.handlers import my_data as my_data_handler
    dp.include_router(my_data_handler.router)
    # «В сделку» у пересланного сообщения клиента — кнопка, не reply.
    from bot.handlers import deal_from_message as deal_msg_handler
    dp.include_router(deal_msg_handler.router)
    # Пульт продаж: «Вернуть боту» / «Взять диалог» у уведомления о заявке.
    from bot.handlers import sales_desk as sales_desk_handler
    dp.include_router(sales_desk_handler.router)
    dp.include_router(relay_handler.router)  # relay last — catches F.reply_to_message
    # admin message handler AFTER relay so FSM handlers take priority
    # Журнал действий админов: каждая кнопка и команда двух админ-роутеров
    # уходит в admin_audit_log (bot/middlewares/admin_audit.py).
    from bot.middlewares import admin_audit as _admin_audit
    _admin_audit.install(admin_users_handler.router, admin_handler.router)
    dp.include_router(admin_users_handler.router)
    dp.include_router(admin_handler.router)
    # Строго последним: сюда доходят только нажатия, которые не взял никто,
    # и человек получает объяснение вместо вечных «часиков» на кнопке.
    from bot.handlers import stale_button as stale_button_handler
    dp.include_router(stale_button_handler.router)
    dp.error.register(_global_error_handler)
    install_error_monitoring(dp)
    return dp


def _shutdown_warning(message, *args) -> None:
    """A broken diagnostic sink must not interrupt teardown."""
    try:
        log.warning(message, *args)
    except Exception:
        pass


async def _close_runtime_resources(pool, http, bot) -> None:
    """Attempt all final closes; preserve cancellation or the first failure."""
    failure = None
    for name, resource in (("pool", pool), ("http", http), ("bot-session", bot.session)):
        try:
            await resource.close()
        except (Exception, asyncio.CancelledError) as exc:
            if failure is None:
                failure = name, exc
            elif isinstance(exc, asyncio.CancelledError) and not isinstance(failure[1], asyncio.CancelledError):
                _shutdown_warning("Ошибка закрытия %s (%s)", failure[0], type(failure[1]).__name__)
                failure = name, exc
            else:
                _shutdown_warning("Дополнительная ошибка закрытия %s (%s)", name, type(exc).__name__)
    if failure is not None:
        raise failure[1]


async def main() -> None:
    install_button_style_patch()
    # Ошибки во внешний сервис (SENTRY_DSN) — первым делом: падение на старте
    # (миграции, пул) тоже должно до него доехать. Без переменной — ничего.
    from services import observability as _observability
    _observability.init_error_tracking()

    # Без отдельного ключа шифрования не стартуем вовсе (services/token_vault):
    # ключ из токена бота делал утечку одного токена утечкой всех сессий.
    # Падаем ДО health-сервера: Railway не примет такой деплой и оставит
    # работать прежний, а в логе будет ровно одна понятная строка.
    from services.token_vault import VaultKeyMissing, require_vault_key
    try:
        require_vault_key()
    except VaultKeyMissing as exc:
        log.critical("Запуск остановлен: %s", exc)
        raise SystemExit(2) from None

    bot_session = AiohttpSession()
    # Проверка сертификата Telegram ВКЛЮЧЕНА: токен бота едет в каждом адресе
    # Bot API, и без проверки его забирает любой посредник на пути
    # (services/security.outbound_ssl_context).
    bot_session._connector_init["ssl"] = outbound_ssl_context()

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        session=bot_session,
    )
    # Экран, собранный из большого списка, длиннее 4096 знаков Telegram
    # отвергает целиком — защита на сессии режет его по строкам (long_text_guard).
    from bot.utils import long_text_guard
    long_text_guard.install(bot)
    # Health-first: биндим $PORT МИНИМАЛЬНЫМ сервером ДО create_pool (миграции могут
    # быть медленными на холодной/большой БД). Railway health-check проходит сразу —
    # «Application failed to respond» становится невозможным. Реальный сервер займёт
    # порт после готовности (bootstrap останавливается перед его стартом).
    await _start_bootstrap_health_server()
    _set_boot_phase("db-pool+migrations")
    pool = await _create_pool_resilient()
    _set_boot_phase("init")
    # Диагностика подключения к БД — печатает host и число записей в ключевых
    # таблицах в ЛОГ. Нужна при инциденте «данные пропали»: видно, в ту ли базу
    # смотрим и есть ли данные — без SQL-клиента. КРИТИЧНО: только в ФОНЕ и с
    # таймаутом. Синхронно в пути старта она вешала бы бот, если count(*) на
    # большой/залоченной таблице тормозит — старт бота важнее диагностики.
    async def _db_diag() -> None:
        try:
            async def _run():
                async with pool.acquire() as _dc:
                    _dbname = await _dc.fetchval("SELECT current_database()")
                    _host = await _dc.fetchval("SELECT inet_server_addr()::text")
                    _counts = {}
                    for _t in ("tg_accounts", "user_proxies", "operation_queue",
                               "managed_channels", "managed_bots", "users"):
                        try:
                            _counts[_t] = await _dc.fetchval(
                                f"SELECT count(*) FROM {_t}")
                        except Exception:
                            _counts[_t] = "нет таблицы"
                    log.warning("DB-DIAG ▸ database=%s host=%s ▸ %s", _dbname, _host,
                                " ".join(f"{k}={v}" for k, v in _counts.items()))
            await asyncio.wait_for(_run(), timeout=20)
        except Exception:
            log.warning("DB-DIAG: диагностика не отработала (таймаут/ошибка)", exc_info=True)
    _spawn(_db_diag(), name="db_diag")
    fsm_storage = await PostgresFSMStorage.create(pool)
    dp = build_dispatcher(fsm_storage)

    # Load persistent platform settings
    from database import db as _db
    from bot.utils.subscription import set_free_mode

    # Под try, как соседние блоки настроек: до старта HTTP-сервера ещё далеко, и
    # исключение здесь убивает процесс раньше, чем поднимется мини-апп.
    try:
        _fm = await _db.get_platform_setting(pool, "free_mode", "false")
        set_free_mode(_fm == "true")
        log.info("Free Mode on startup: %s", "ON" if _fm == "true" else "OFF")
    except Exception:
        log.warning("failed to load free_mode setting", exc_info=True)

    # Тумблер уведомлений о новых пользователях — восстанавливаем из БД
    try:
        from bot.handlers.admin import set_notify_new_users
        _nn = await _db.get_platform_setting(pool, "notify_new_users", "true")
        set_notify_new_users(_nn == "true")
        log.info("Notify-new-users on startup: %s", "ON" if _nn == "true" else "OFF")
    except Exception:
        log.warning("failed to load notify_new_users setting", exc_info=True)

    # Под try, как соседние блоки настроек: до старта HTTP-сервера ещё далеко, и
    # исключение здесь убивает процесс ДО того, как мини-апп начнёт отвечать.
    # Гейт подписки — не то, ради чего стоит терять весь продукт.
    try:
        _gate_val = await _db.get_platform_setting(pool, "gate_enabled", "false")
        set_gate_enabled(_gate_val == "true")
        _gate_chs = await _db.get_subscription_gate_channels(pool)
        set_gate_channels(_gate_chs)
        log.info("Subscription gate on startup: %s (%d channels)",
                 "ON" if _gate_val == "true" else "OFF", len(_gate_chs))
    except Exception:
        log.warning("failed to load subscription gate settings", exc_info=True)

    # Рубильники функций, которые пишут клиентам (переключаются в мини-аппе).
    try:
        from services import platform_switches
        await platform_switches.load(pool)
    except Exception:
        log.warning("failed to load platform switches", exc_info=True)

    # AI-ключи из БД (настраиваются из админ-панели) — приоритет над env.
    # Без них narrative/growth/ai-assistant/SEO-AI не работают.
    try:
        from services.ai_keys import PROVIDERS as _AI_KEY_PROVIDERS
        from services.ai_providers import set_ai_keys, configured_providers
        from services.token_vault import decrypt_token
        _ai_map = {}
        # Тот же список, что в мини-аппе: ключ нового провайдера, заданный там,
        # подхватывается и после рестарта.
        for _pid, _label, _skey, _env_name in _AI_KEY_PROVIDERS:
            _val = await _db.get_platform_setting(pool, _skey, "")
            if _val:
                _ai_map[_env_name] = decrypt_token(_val)  # хранится зашифрованным
        # «Claude без ключа» (ambient) — незашифрованный флаг (не секрет).
        if await _db.get_platform_setting(pool, "ai_anthropic_ambient", ""):
            _ai_map["ANTHROPIC_USE_AMBIENT"] = "1"
        if _ai_map:
            set_ai_keys(_ai_map)
        log.info("AI providers on startup: %d configured", len(configured_providers()))
    except Exception:
        log.warning("failed to load AI keys from DB", exc_info=True)

    # Платёжные кошельки из БД (настраиваются из UI) — приоритет над env.
    try:
        from bot.handlers.subscription import set_pay_config
        _pay_map = {}
        for _env_name, _skey in (
            ("TRON_WALLET", "pay_tron_wallet"),
            ("TON_WALLET", "pay_ton_wallet"),
            # Звёзд за $1 для оплаты подписки Stars — тот же экран настройки.
            ("STARS_PER_USD", "pay_stars_per_usd"),
        ):
            _val = await _db.get_platform_setting(pool, _skey, "")
            if _val:
                _pay_map[_env_name] = _val
        # Оплата картой через провайдера Telegram Payments: токен в базе
        # зашифрован (token_vault), в окружение не попадает.
        from bot.handlers.subscription import _CARD_KEYS
        for _env_name, _skey in _CARD_KEYS.items():
            _val = await _db.get_platform_setting(pool, _skey, "")
            if _val and _env_name == "CARD_PROVIDER_TOKEN":
                from services.token_vault import decrypt_token
                _val = decrypt_token(_val)
            if _val:
                _pay_map[_env_name] = _val
        if _pay_map:
            set_pay_config(_pay_map)
        log.info("Payment wallets on startup: %d configured from DB", len(_pay_map))
    except Exception:
        log.warning("failed to load payment wallets from DB", exc_info=True)

    # TON_API_KEY / TON_RATE — те же настройки из той же админ-панели
    # («⚙️ Настройка оплаты»), но живут только в os.environ этого процесса:
    # msg_payment_setting_value() пишет их через os.environ[key]=value, а не
    # через _PAY_OVERRIDES (в отличие от кошельков), поэтому и восстанавливать
    # их нужно тем же способом — иначе после каждого рестарта курс/ключ молча
    # откатывались на дефолт из env/.env (TON_RATE по умолчанию 3.0),
    # и платежи считались по устаревшему курсу без единого предупреждения.
    try:
        for _env_name, _skey in (
            ("TON_API_KEY", "pay_ton_api_key"),
            ("TON_RATE", "pay_ton_rate"),
        ):
            _val = await _db.get_platform_setting(pool, _skey, "")
            if _val:
                os.environ[_env_name] = _val
    except Exception:
        log.warning("failed to load TON_API_KEY/TON_RATE from DB", exc_info=True)

    # Self-heal критичных столбцов ДО обслуживания запросов. Запись session_fp/
    # proxy_fp ломается, если столбца ещё нет (лаг применения schema_v143/v146 при
    # деплое) → «нельзя добавить аккаунт/прокси», а без прокси не работает ничего.
    # create_pool применяет схемы, но это belt-and-suspenders на случай сбоя миграции.
    startup_ddl = (
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS session_fp TEXT",
        "ALTER TABLE user_proxies ADD COLUMN IF NOT EXISTS proxy_fp TEXT",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_user_proxies_owner_fp "
        "ON user_proxies(owner_id, proxy_fp) WHERE proxy_fp IS NOT NULL",
        # Backup Proxy (failover) — колонка нужна до первого запроса (schema_v150).
        "ALTER TABLE user_proxies ADD COLUMN IF NOT EXISTS is_backup BOOLEAN DEFAULT FALSE",
        # Mutual Contacts (взаимные) — колонка нужна до первого uch-запроса (schema_v152).
        "ALTER TABLE unified_contacts ADD COLUMN IF NOT EXISTS is_mutual BOOLEAN DEFAULT FALSE",
        # Честный per-account счётчик Strike в истории (schema_v201) — INSERT в
        # strike_history перечисляет эти колонки; при лаге миграции запись истории
        # падала бы. Аддитивно, DEFAULT 0.
        "ALTER TABLE strike_history ADD COLUMN IF NOT EXISTS accounts_ok INT DEFAULT 0",
        "ALTER TABLE strike_history ADD COLUMN IF NOT EXISTS accounts_flood INT DEFAULT 0",
        "ALTER TABLE strike_history ADD COLUMN IF NOT EXISTS accounts_banned INT DEFAULT 0",
        "ALTER TABLE strike_history ADD COLUMN IF NOT EXISTS accounts_failed INT DEFAULT 0",
        # Внешняя инфраструктура цели (домены/APWG/регистратор) — история их пишет,
        # без колонок запись падала бы при лаге миграции. Аддитивно, DEFAULT 0.
        "ALTER TABLE strike_history ADD COLUMN IF NOT EXISTS infra_domains INT DEFAULT 0",
        "ALTER TABLE strike_history ADD COLUMN IF NOT EXISTS infra_apwg_sent INT DEFAULT 0",
        "ALTER TABLE strike_history ADD COLUMN IF NOT EXISTS infra_registrar_sent INT DEFAULT 0",
        # Отметка отправленного шага воронки — её пишут ДО отправки, чтобы
        # рестарт между отправкой и продвижением не послал тот же шаг живому
        # человеку второй раз. Без колонки claim падал бы при лаге миграции.
        "ALTER TABLE auto_funnel_runs ADD COLUMN IF NOT EXISTS last_sent_step INT",
        # Счётчик подряд идущих срывов шага: без него один блип БД писал
        # воронке человека status='error' навсегда.
        "ALTER TABLE auto_funnel_runs ADD COLUMN IF NOT EXISTS fail_count INT DEFAULT 0",
        # Подписка воронки, переданная движку сценариев (schema_v283): оба
        # старых исполнителя фильтруют по ней — без колонки встали бы оба.
        "ALTER TABLE funnel_subscriptions ADD COLUMN IF NOT EXISTS workflow_run_id BIGINT",
        "ALTER TABLE auto_funnel_runs ADD COLUMN IF NOT EXISTS workflow_run_id BIGINT",
        # Бот на вебхуке (schema_v225/v285): опрос фильтрует по use_webhook,
        # сверка вебхуков — по webhook_failed_at.
        "ALTER TABLE managed_bots ADD COLUMN IF NOT EXISTS use_webhook BOOLEAN DEFAULT FALSE",
        "ALTER TABLE managed_bots ADD COLUMN IF NOT EXISTS webhook_failed_at TIMESTAMPTZ",
        # Device-fingerprint tg_accounts — без них check_accounts_health и другие
        # запросы с device-полями падали при лаге миграции (поздние колонки).
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS device_model TEXT",
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS system_version TEXT",
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS app_version TEXT",
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS lang_code TEXT",
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS system_lang_code TEXT",
        # CF relay (schema_v153): имя файла v153 было занято двумя агентами, из-за чего
        # раннер миграций пропускал CF-версию (тот же basename уже 'ok') → колонки не
        # было, а get_account_for_telethon/_ACCOUNT_COLS её селектят → падал ВЕСЬ путь
        # загрузки аккаунта (синк контактов «column a.cf_relay_url does not exist»).
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS cf_relay_url TEXT",
        # Отметка конфликта сессии (schema_v185). Её читают ОБА монитора здоровья
        # и пассивное самолечение кулдаунов — то есть при лаге миграции ломается
        # ровно то, что возвращает флот в строй, и флот остаётся запаркованным.
        # История с cf_relay_url выше показывает, что лаг здесь не гипотетический.
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS session_conflict_at TIMESTAMPTZ",
        # Хартбиты процессов (schema_v186) — страж «одной реплики» пишет сюда на
        # старте; без таблицы guard молча не работал бы (лаг миграции).
        "CREATE TABLE IF NOT EXISTS process_heartbeats ("
        "worker_id TEXT PRIMARY KEY, role TEXT NOT NULL DEFAULT 'all', "
        "started_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "last_seen TIMESTAMPTZ NOT NULL DEFAULT now())",
        # Отметка «журнал целей убран» (schema_v247) — без неё повтор по
        # операции, журнал которой уборка уже удалила, сделает все цели заново.
        "ALTER TABLE operation_queue ADD COLUMN IF NOT EXISTS "
        "journal_pruned BOOLEAN NOT NULL DEFAULT FALSE",
        # Аренда исполнителя (schema_v246) — от неё зависит, разбирает ли процесс
        # очередь вообще. При лаге миграции запрос аренды падает, и правило «один
        # исполнитель» держится только fail-open'ом, то есть не держится.
        "CREATE TABLE IF NOT EXISTS executor_lease ("
        "id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1), "
        "worker_id TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'all', "
        "acquired_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "renewed_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "expires_at TIMESTAMPTZ NOT NULL)",
        # Состояние безопасного инвайтинга по чату (schema_v187) — governor пишет
        # сюда темп/паузы/исходы; без таблицы safe-режим молча не работал бы.
        "CREATE TABLE IF NOT EXISTS chat_invite_state ("
        "chat_key TEXT NOT NULL, owner_id BIGINT NOT NULL, "
        "window_start TIMESTAMPTZ, window_count INTEGER NOT NULL DEFAULT 0, "
        "paused_until TIMESTAMPTZ, pause_reason TEXT, "
        "invited_total INTEGER NOT NULL DEFAULT 0, joined_total INTEGER NOT NULL DEFAULT 0, "
        "left_total INTEGER NOT NULL DEFAULT 0, reported_total INTEGER NOT NULL DEFAULT 0, "
        "flood_hits INTEGER NOT NULL DEFAULT 0, liveness_score DOUBLE PRECISION, "
        "liveness_checked_at TIMESTAMPTZ, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "PRIMARY KEY (owner_id, chat_key))",
        # Авто-реабилитация ограниченных аккаунтов (schema_v188) — стейт-машина
        # спам-блок→прогрев→перепроверка→возврат пишет сюда; без таблицы цикл
        # реабилитации молча простаивал бы при лаге миграции.
        "CREATE TABLE IF NOT EXISTS account_rehab_state ("
        "acc_id BIGINT PRIMARY KEY, owner_id BIGINT NOT NULL, "
        "phase TEXT NOT NULL DEFAULT 'appeal', kind TEXT, "
        "attempts INTEGER NOT NULL DEFAULT 0, appeal_count INTEGER NOT NULL DEFAULT 0, "
        "warm_cycles INTEGER NOT NULL DEFAULT 0, warm_actions INTEGER NOT NULL DEFAULT 0, "
        "note TEXT, first_seen TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "last_action_at TIMESTAMPTZ, next_action_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "freed_at TIMESTAMPTZ, updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "CREATE INDEX IF NOT EXISTS idx_account_rehab_due "
        "ON account_rehab_state(next_action_at) "
        "WHERE phase IN ('appeal', 'warming', 'recheck')",
        # Метка «об итоге восстановления уже сообщили» (schema_v197). Без неё
        # выборка уведомлений падает и итог восстановления снова становится
        # немым — то есть ровно то, что эта колонка и лечит.
        "ALTER TABLE account_rehab_state ADD COLUMN IF NOT EXISTS notified_phase TEXT",
        # Центр восстановления (тот же список — в INLINE_MIGRATIONS mini_app_api): история шагов, настройки
        # владельца, дата снятия и повторные блоки. Без них заведение и шаги
        # цикла падали бы целиком при лаге миграции.
        "ALTER TABLE account_rehab_state ADD COLUMN IF NOT EXISTS release_at TIMESTAMPTZ",
        "ALTER TABLE account_rehab_state ADD COLUMN IF NOT EXISTS relapses INTEGER NOT NULL DEFAULT 0",
        "CREATE TABLE IF NOT EXISTS account_rehab_events ("
        "id BIGSERIAL PRIMARY KEY, acc_id BIGINT NOT NULL, owner_id BIGINT NOT NULL, "
        "at TIMESTAMPTZ NOT NULL DEFAULT now(), step TEXT NOT NULL, outcome TEXT, detail TEXT)",
        "CREATE INDEX IF NOT EXISTS idx_rehab_events_acc ON account_rehab_events(acc_id, at DESC)",
        "CREATE TABLE IF NOT EXISTS rehab_settings ("
        "owner_id BIGINT PRIMARY KEY, paused BOOLEAN NOT NULL DEFAULT FALSE, "
        "auto_appeal BOOLEAN NOT NULL DEFAULT TRUE, pace TEXT NOT NULL DEFAULT 'normal', "
        "max_rechecks INTEGER NOT NULL DEFAULT 8, rest_hours INTEGER NOT NULL DEFAULT 24, "
        "notify_freed BOOLEAN NOT NULL DEFAULT TRUE, notify_stuck BOOLEAN NOT NULL DEFAULT TRUE, "
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        # Профильные факты для риск-движка инвайтинга (schema_v160). Их читает
        # flood_engine.account_risk_factors в КАЖДОМ расчёте суточного лимита —
        # при лаге миграции запрос падал бы на каждом батче инвайта.
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS is_premium BOOLEAN",
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS has_photo BOOLEAN",
        "ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS profile_checked_at TIMESTAMPTZ",
        # cf_worker_pool + уникальный индекс (для деплоя CF-пула) — по той же причине.
        "CREATE TABLE IF NOT EXISTS cf_worker_pool ("
        "id SERIAL PRIMARY KEY, owner_id BIGINT NOT NULL, worker_url TEXT NOT NULL, "
        "region TEXT DEFAULT 'auto', status TEXT DEFAULT 'active', "
        "assigned_accounts INTEGER DEFAULT 0, last_used_at TIMESTAMPTZ, "
        "created_at TIMESTAMPTZ DEFAULT NOW())",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_cf_worker_pool_owner_url "
        "ON cf_worker_pool(owner_id, worker_url)",
        # fail_streak: дебаунс «мёртвого» воркера — помечаем down только после N
        # подряд неудачных health-пингов (разовый сетевой блип не двигает аккаунты).
        "ALTER TABLE cf_worker_pool ADD COLUMN IF NOT EXISTS fail_streak INTEGER DEFAULT 0",
        # Привязка бота к аккаунту-создателю (schema_v162). Читается сразу на
        # экране «Боты аккаунта» и пишется Bot Factory — при лаге миграции запрос
        # /account/{id}/bots падал бы с «column acc_id does not exist».
        "ALTER TABLE managed_bots ADD COLUMN IF NOT EXISTS acc_id INTEGER",
        "CREATE INDEX IF NOT EXISTS idx_managed_bots_acc_id ON managed_bots(acc_id)",
        # Контакты: пометка «личный/исключён из работы» (schema_v211). Читается
        # _segment_where на рабочем пути — при лаге миграции путь падал бы.
        "ALTER TABLE unified_contacts ADD COLUMN IF NOT EXISTS excluded BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE unified_contacts ADD COLUMN IF NOT EXISTS excluded_at TIMESTAMPTZ",
        # Менеджер по продажам: минимальный заказ/порог доставки по товару и правила
        # заказа на уровне персоны (schema_v205). Их читает build_system_prompt и
        # пишут add_product/update_persona — при лаге миграции путь падал бы с
        # «column min_qty/order_rules does not exist». Аддитивно, безопасные DEFAULT.
        "ALTER TABLE bot_sales_products ADD COLUMN IF NOT EXISTS min_qty INT NOT NULL DEFAULT 1",
        "ALTER TABLE bot_sales_products ADD COLUMN IF NOT EXISTS unit TEXT NOT NULL DEFAULT 'шт'",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS order_rules TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS payment_details TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS payment_via_operator BOOLEAN NOT NULL DEFAULT FALSE",
        # Менеджер по продажам «готовый продукт» (schema_v206): часы работы, стиль
        # продаж, пороги заказа/доставки, фоллоуап, антифлуд, скидки, 18+, оплата;
        # расширение товара. Читаются build_system_prompt/handle_incoming.
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS work_start TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS work_end TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS work_days TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS tz_offset INT NOT NULL DEFAULT 0",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS offhours_message TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS sales_intensity TEXT NOT NULL DEFAULT 'balanced'",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS scope_guard BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS greeting_by_time BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS min_order_total INT NOT NULL DEFAULT 0",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS free_delivery_threshold INT NOT NULL DEFAULT 0",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS followup_enabled BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS followup_delay_min INT NOT NULL DEFAULT 60",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS followup_message TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS rate_limit_per_min INT NOT NULL DEFAULT 0",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS discount_max_percent INT NOT NULL DEFAULT 0",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS require_age_confirm BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS age_confirm_message TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS require_payment_proof BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS notify_channel_chat_id BIGINT",
        "ALTER TABLE bot_sales_dialogs ADD COLUMN IF NOT EXISTS followup_sent_at TIMESTAMPTZ",
        "ALTER TABLE bot_sales_dialogs ADD COLUMN IF NOT EXISTS age_confirmed BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE bot_sales_products ADD COLUMN IF NOT EXISTS stock_qty INT",
        "ALTER TABLE bot_sales_products ADD COLUMN IF NOT EXISTS related_skus TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE bot_sales_products ADD COLUMN IF NOT EXISTS variants JSONB NOT NULL DEFAULT '[]'",
        # База знаний (FAQ) и эталонные примеры менеджера (schema_v207). Читаются
        # на пользовательском маршруте persona detail и в handle_incoming — при
        # лаге миграции путь падал бы. CREATE TABLE идемпотентен.
        "CREATE TABLE IF NOT EXISTS bot_sales_faq ("
        "id BIGSERIAL PRIMARY KEY, persona_id BIGINT NOT NULL, owner_id BIGINT NOT NULL, "
        "question TEXT NOT NULL DEFAULT '', answer TEXT NOT NULL DEFAULT '', "
        "keywords TEXT NOT NULL DEFAULT '', priority INT NOT NULL DEFAULT 0, "
        "is_active BOOLEAN NOT NULL DEFAULT TRUE, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "CREATE TABLE IF NOT EXISTS bot_sales_examples ("
        "id BIGSERIAL PRIMARY KEY, persona_id BIGINT NOT NULL, owner_id BIGINT NOT NULL, "
        "user_msg TEXT NOT NULL DEFAULT '', assistant_msg TEXT NOT NULL DEFAULT '', "
        "ord INT NOT NULL DEFAULT 0, created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        # Способы доставки, промокоды и поля скидки в заказе (schema_v208).
        "CREATE TABLE IF NOT EXISTS bot_sales_delivery ("
        "id BIGSERIAL PRIMARY KEY, persona_id BIGINT NOT NULL, owner_id BIGINT NOT NULL, "
        "name TEXT NOT NULL DEFAULT '', price_cents INT NOT NULL DEFAULT 0, "
        "eta TEXT NOT NULL DEFAULT '', zones TEXT NOT NULL DEFAULT '', "
        "is_active BOOLEAN NOT NULL DEFAULT TRUE, created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "CREATE TABLE IF NOT EXISTS bot_sales_promos ("
        "id BIGSERIAL PRIMARY KEY, persona_id BIGINT NOT NULL, owner_id BIGINT NOT NULL, "
        "code TEXT NOT NULL DEFAULT '', percent INT NOT NULL DEFAULT 0, "
        "min_total_cents INT NOT NULL DEFAULT 0, is_active BOOLEAN NOT NULL DEFAULT TRUE, "
        "expires_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "ALTER TABLE bot_sales_orders ADD COLUMN IF NOT EXISTS discount_cents INT NOT NULL DEFAULT 0",
        "ALTER TABLE bot_sales_orders ADD COLUMN IF NOT EXISTS promo_code TEXT NOT NULL DEFAULT ''",
        # Защита от накрутки/ботов (schema_v209). Конфиг/эпизоды читаются в горячем
        # пути поллера и на маршрутах карточки бота; suspect исключается из
        # аудитории рассылок — при лаге миграции путь падал бы.
        "CREATE TABLE IF NOT EXISTS bot_flood_config ("
        "bot_id BIGINT PRIMARY KEY, owner_id BIGINT NOT NULL, "
        "mode TEXT NOT NULL DEFAULT 'off', threshold_per_min INT NOT NULL DEFAULT 30, "
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "CREATE TABLE IF NOT EXISTS bot_flood_events ("
        "id BIGSERIAL PRIMARY KEY, bot_id BIGINT NOT NULL, owner_id BIGINT NOT NULL, "
        "started_at TIMESTAMPTZ NOT NULL DEFAULT now(), last_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "peak_per_min INT NOT NULL DEFAULT 0, suspected_count INT NOT NULL DEFAULT 0, "
        "mode TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active')",
        "ALTER TABLE bot_users ADD COLUMN IF NOT EXISTS suspect BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE bot_users ADD COLUMN IF NOT EXISTS flagged_at TIMESTAMPTZ",
        "CREATE INDEX IF NOT EXISTS idx_bot_users_suspect ON bot_users(bot_id) WHERE suspect",
        # Telegram-облако (schema_v212). Манифест файлов/кусков + квоты + v1-бэкенд
        # хранения в БД. Читается на маршрутах /api/miniapp/cloud/* — при лаге
        # миграции путь падал бы. Все CREATE идемпотентны.
        "CREATE TABLE IF NOT EXISTS tg_cloud_files ("
        "id BIGSERIAL PRIMARY KEY, owner_id BIGINT NOT NULL, name TEXT NOT NULL DEFAULT '', "
        "size_bytes BIGINT NOT NULL DEFAULT 0, chunk_count INT NOT NULL DEFAULT 0, "
        "sha256 TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending', "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "CREATE INDEX IF NOT EXISTS idx_tg_cloud_files_owner ON tg_cloud_files(owner_id, id DESC)",
        "CREATE TABLE IF NOT EXISTS tg_cloud_chunks ("
        "id BIGSERIAL PRIMARY KEY, file_id BIGINT NOT NULL REFERENCES tg_cloud_files(id) ON DELETE CASCADE, "
        "owner_id BIGINT NOT NULL, ord INT NOT NULL, size_bytes BIGINT NOT NULL DEFAULT 0, "
        "sha256 TEXT NOT NULL DEFAULT '', acc_id BIGINT, channel_id BIGINT, message_id BIGINT, "
        "locator TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending', UNIQUE(file_id, ord))",
        "CREATE INDEX IF NOT EXISTS idx_tg_cloud_chunks_file ON tg_cloud_chunks(file_id, ord)",
        "CREATE TABLE IF NOT EXISTS tg_cloud_quota ("
        "owner_id BIGINT PRIMARY KEY, limit_bytes BIGINT NOT NULL DEFAULT 0, "
        "used_bytes BIGINT NOT NULL DEFAULT 0, paid BOOLEAN NOT NULL DEFAULT FALSE, "
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "CREATE TABLE IF NOT EXISTS tg_cloud_blobs ("
        "locator TEXT PRIMARY KEY, owner_id BIGINT NOT NULL, data BYTEA NOT NULL, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        # Избыточность кусков (schema_v213): несколько реплик на разных хранителях —
        # доступ к файлу переживает баны части флота. Читается на скачивании/heal.
        "CREATE TABLE IF NOT EXISTS tg_cloud_chunk_locs ("
        "id BIGSERIAL PRIMARY KEY, "
        "chunk_id BIGINT NOT NULL REFERENCES tg_cloud_chunks(id) ON DELETE CASCADE, "
        "owner_id BIGINT NOT NULL, replica INT NOT NULL DEFAULT 0, acc_id BIGINT, "
        "channel_id BIGINT, message_id BIGINT, locator TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'stored', created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "UNIQUE(chunk_id, locator))",
        "CREATE INDEX IF NOT EXISTS idx_tg_cloud_locs_chunk ON tg_cloud_chunk_locs(chunk_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_tg_cloud_locs_acc ON tg_cloud_chunk_locs(acc_id) WHERE acc_id IS NOT NULL",
        # Флот-транспорт (schema_v214): привязка аккаунт-хранитель → канал-склад.
        "CREATE TABLE IF NOT EXISTS tg_cloud_storekeepers ("
        "acc_id BIGINT PRIMARY KEY, owner_id BIGINT NOT NULL, channel_id BIGINT NOT NULL, "
        "access_hash BIGINT NOT NULL DEFAULT 0, created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
        "CREATE INDEX IF NOT EXISTS idx_tg_cloud_storekeepers_owner ON tg_cloud_storekeepers(owner_id)",
    )
    try:
        from database.startup_repairs import apply_startup_repairs, repair_subscription_plan_constraint

        await apply_startup_repairs(pool, startup_ddl, log)
        await repair_subscription_plan_constraint(pool, log)
    except Exception:
        log.warning("startup: column repair pass did not finish", exc_info=True)

    # Обобщённый доктор схемы — покрывает ВСЕ объекты автоматически, без ручного
    # списка выше. Сверяет ожидаемую схему (из самих schema_v*.sql) с фактической
    # БД и аддитивно до-создаёт недостающие таблицы/колонки (случай cf_relay_url:
    # миграция не доехала из-за коллизии basename → колонки нет → падал весь путь,
    # где она упомянута). Ручной блок оставлен belt-and-suspenders; доктор ловит и
    # то, что в него забыли добавить. Fail-soft: сам не роняет старт.
    try:
        from database import schema_doctor
        await schema_doctor.heal(pool)
    except Exception:
        log.warning("startup: доктор схемы не отработал", exc_info=True)

    # Init op_worker DB pool and reset stale in_operation flags from previous process
    op_worker.init_op_worker_pool(pool)
    # Тоже под try: разбор залипших флагов прошлого процесса полезен, но ради
    # него нельзя терять весь продукт — аренды всё равно истекают сами по сроку.
    try:
        await op_worker.reset_stale_in_operation(pool)
    except Exception:
        log.warning("startup: не удалось снять залипшие in_operation", exc_info=True)

    # Финализируем «зависшие» парсер-раны (pending/running > 1ч): раньше сбой
    # client.connect() оставлял их в вечном 'pending' — чистим сироты при старте.
    try:
        _stale = await _db.finalize_stale_parser_runs(pool)
        if _stale:
            log.info("startup: finalized %d stale parser_runs → failed", _stale)
    except Exception:
        log.warning("startup: failed to finalize stale parser_runs", exc_info=True)

    # Send deployment notification to admins on startup (detects new deploys)
    _spawn(deploy_notifier.notify_deploy(pool, bot), name="deploy_notifier")

    # Register bot commands (shows in Telegram "/" menu)
    #
    # ПОД TRY — И ЭТО ВАЖНО. Вызов ходит в api.telegram.org и стоит НА ПУТИ К
    # СТАРТУ HTTP-СЕРВЕРА: мини-апп начинает отдаваться примерно на сотню строк
    # ниже. Любая ошибка здесь — сетевой блип, 429, 5xx на стороне Telegram,
    # временно недоступный токен — роняла ВЕСЬ процесс до того, как поднимется
    # веб. Дальше restartPolicyMaxRetries=10 в railway.json: десять падений
    # подряд, и платформа перестаёт перезапускать сервис. Снаружи это
    # «приложение не загружается» — притом что с самим приложением всё в
    # порядке, а меню команд — вещь косметическая и переустановится на
    # следующем старте.
    from aiogram.types import BotCommand

    # В меню команд — без двойников. Раньше там было 16 пунктов: /menu рядом
    # со /start, /tasks рядом с операциями, английское «Spintax» и /promo,
    # который у большинства упирается в замок. Остальные команды работают,
    # если их набрать, и открываются из меню бота.
    _commands = (
        [
            BotCommand(command="start", description="🏠 Главное меню"),
            BotCommand(command="summary", description="📊 Итоги за день"),
            BotCommand(command="pulse", description="💓 Пульс флота — кто на паузе и почему"),
            BotCommand(command="budget", description="💸 Экономика флота — где утекает бюджет"),
            BotCommand(command="accounts", description="📱 Мои аккаунты"),
            BotCommand(command="post", description="✍️ Быстрый пост в каналы"),
            BotCommand(command="ops", description="⚡ Операции: что идёт и чем кончилось"),
            BotCommand(command="scenarios", description="🤖 Сценарии: сводка, повтор упавших"),
            BotCommand(command="find", description="🔍 Найти функцию"),
            BotCommand(command="app", description="📱 Открыть приложение"),
            BotCommand(command="subscription", description="💳 Подписка и тариф"),
            BotCommand(command="about", description="✨ Что умеет Infragram"),
            BotCommand(command="cancel", description="Отменить текущее действие"),
        ]
    )
    async def _register_bot_commands() -> None:
        # Меню не нужно для готовности HTTP: медленный ответ Telegram не
        # должен удерживать Mini App или расходовать бюджет health-check.
        try:
            await asyncio.wait_for(bot.set_my_commands(_commands), timeout=15)
        except Exception:
            log.warning("не удалось обновить меню команд; HTTP продолжает работать",
                        exc_info=True)

    # Общий клиент возит токены подключённых ботов и ключи ИИ — сертификат
    # проверяется. Запросы к заведомо недоверенным прокси выключают проверку
    # сами, на своём вызове.
    ssl_ctx = outbound_ssl_context()
    connector = aiohttp.TCPConnector(ssl=ssl_ctx, limit=200, limit_per_host=50)
    http = aiohttp.ClientSession(connector=connector)

    _svc_stagger_index = 0

    # Падение фонового сервиса уходит админу сообщением, а не только в лог (D27).
    _svc_alert = platform_alert.make_alerter(pool, bot)

    async def _resilient(name: str, fn, *args, updates: bool = False):
        """Wrap a background service factory with auto-restart on crash.
        fn(*args) is called fresh each restart so the coroutine is never reused.
        Stagger startup so all services don't hit DB simultaneously.

        РОЛЬ ПРОЦЕССА (находка аудита №2). Сейчас бот, HTTP-API на 500+ маршрутов
        и ~49 фоновых циклов делят один интерпретатор и один GIL: потолок
        массовых операций общий на всех клиентов, а сбой в фоне роняет и бота.
        `ROLE` позволяет запустить тот же образ разными процессами:
            all    — всё в одном (ЗНАЧЕНИЕ ПО УМОЛЧАНИЮ, поведение как раньше);
            web    — только HTTP и бот, без фоновых циклов;
            worker — только фоновые циклы, без обслуживания Telegram-апдейтов.
        Гейт стоит ЗДЕСЬ, в одной точке, а не в 49 местах создания задач.

        `updates=True` — сервис сам обслуживает Telegram-апдейты (боты-зеркала):
        ему место там, где принимают апдейты (web, all), а не в исполнителе.
        В роль worker такие сервисы не попадают ветками ниже: воркер не
        доходит ни до вебхука, ни до поллинга (ROADMAP R2).
        """
        if _ROLE == "web" and not updates:
            log.debug("ROLE=web: фоновый сервис %s не запускается", name)
            return
        nonlocal _svc_stagger_index
        _svc_stagger_index += 1
        _kw = dict(
            restart_delay=30.0,
            start_delay=_svc_stagger_index * 2,   # разносим старты по 2с
            restart_on_return=False,              # вернулся значит выключен
            alert=_svc_alert,                     # падение — админу (D27)
        )
        # ГОРИЗОНТАЛЬНЫЙ ИСПОЛНИТЕЛЬ (OP_SHARDED_EXECUTOR=1): операции разбирают
        # все процессы, а фоновые циклы — один лидер, иначе каждый лишний
        # процесс удваивал бы прогрев, призрака, авто-ответы и прочие реальные
        # действия аккаунтов. Исключения — то, что обслуживает память ЭТОГО
        # процесса (буферы, синк темпа, реестр задач) и сам исполнитель.
        if (_rguard_main.sharded_executor()
                and name not in _PER_PROCESS_SERVICES):
            await service_supervisor.supervise_while_leader(
                name, fn, *args, is_leader=_rguard_main.holds_executor_lease, **_kw)
            return
        # Сам цикл присмотра живёт в services/service_supervisor.py: вложенной
        # функцией он был непроверяем, и там пряталось зависание всего процесса
        # на сервисе, выключенном настройкой (подробности — в докстринге модуля).
        await service_supervisor.supervise(name, fn, *args, **_kw)

    async def _web_resilient(name: str, fn, *args):
        """Как _resilient, но БЕЗ гейта роли, без разноса стартов и с перезапуском в 5с.

        Сюда идёт то, что обязано работать в ЛЮБОЙ роли: HTTP-сервер (должен
        занять PORT раньше, чем Railway начнёт проверять здоровье) и сервисы,
        от которых зависит обслуживание запросов в роли web.
        """
        await service_supervisor.supervise(
            name, fn, *args,
            restart_delay=5.0,
            # Сетевому сервису положено работать всегда: вернулся — поднимаем
            # снова, но через паузу, а не вхолостую в тесном цикле.
            restart_on_return=True,
            alert=_svc_alert,
        )

    # Определяем webhook режим ДО старта сервера, чтобы передать dp в payment_webhook
    _webhook_path = "/webhook"
    _webhook_url = os.getenv("WEBHOOK_URL") or None
    _allowed_updates = [
        "message", "callback_query", "inline_query",
        "chosen_inline_result", "pre_checkout_query",
        # Покупки из любого чата: упоминание главного бота в чате, где его нет.
        "guest_message",
        # «Хранилище» (Echo Vault): без этих типов Telegram НЕ доставит
        # business-апдейты и архив останется пустым.
        "business_connection", "business_message",
        "edited_business_message", "deleted_business_messages",
        # «Модератор чатов»: my_chat_member — чтобы поймать выдачу боту админки
        # (авто-активация охраны); chat_member — трекинг входов/выходов участников.
        "my_chat_member", "chat_member",
        # Заявки на вступление в каналы/чаты, где главный бот админ:
        # без этого типа Telegram их не присылает, и владелец не узнаёт о заявке.
        "chat_join_request",
        # Manager Mode: managed_bot — Telegram сообщает о создании дочернего бота
        # через нашу ссылку (иначе токен нового бота мы не получим).
        "managed_bot",
    ]

    try:
        # Освобождаем $PORT от bootstrap health-сервера прямо перед стартом реального —
        # окно, когда порт свободен, минимально (мс), Railway health-check его не заметит.
        _set_boot_phase("web-start")
        await _stop_bootstrap_health_server()
        # HTTP server starts FIRST — must bind to PORT immediately for Railway web services.
        # Если задан WEBHOOK_URL — передаём dp чтобы Telegram webhook работал на том же порту.
        # Это предотвращает конфликт двух серверов на одном PORT.
        # Роль уходит в сервер: воркер отдаёт только здоровье (ROADMAP R2).
        _spawn(_web_resilient(
            "payment_webhook", payment_webhook.run, pool, bot,
            dp if _webhook_url else None, _webhook_path, http, _ROLE,
        ))

        _spawn(_register_bot_commands(), name="register_bot_commands")
        _spawn(share_cards.ensure_public_inline(bot), name="infragram_inline_settings")

        # Карта транспорта аккаунтов (релей/прокси) — через _web_resilient, то
        # есть ВО ВСЕХ ролях. Под ROLE=web фоновые циклы не запускаются вовсе, а
        # мини-апп и бот ходят к аккаунтам по своим выборкам, где cf_relay_url
        # почти нигде нет: без карты аккаунт с релеем уйдёт напрямую с host-IP,
        # тогда как операции идут через релей. Два адреса на одну сессию — это
        # AUTH_KEY_DUPLICATED, то есть мёртвый аккаунт.
        from services.account_manager import run_transport_refresh_loop
        _spawn(
            _web_resilient("account_transport_map", run_transport_refresh_loop, pool))

        # Завершённые входы владельца (services/owner_sessions) — во ВСЕХ ролях:
        # запросы мини-аппа обслуживает web, и список отозванных сеансов нужен
        # именно там, иначе завершение работало бы только в одном процессе.
        from services.owner_sessions import run_revocation_sync
        _spawn(_web_resilient("owner_session_revocations", run_revocation_sync, pool))

        # Страж «одной реплики» (ось №3): лимиты флуда живут в памяти процесса, и
        # вторая реплика молча разгоняет темп по флоту → риск бана. Guard бьёт
        # хартбит и громко предупреждает, если реплик больше одной. Во всех ролях.
        # Сторож цикла событий — во ВСЕХ ролях: бот и мини-апп страдают от
        # замирания цикла ровно так же, как операции. Меряет задержку
        # (метрики) и, если цикл встал, снимает стек того, кто его держит.
        from services import loop_lag as _loop_lag
        _spawn(_web_resilient("loop_lag", _loop_lag.run))
        # Тяжёлые ленивые импорты (SDK ИИ) — заранее и в потоке: первый запрос
        # к ИИ иначе грузил их в цикле событий и ставил процесс на 2 с.
        from services import import_warmup as _import_warmup
        _spawn(_import_warmup.warm(), name="import_warmup")
        # Пульс внешнему монитору (MONITOR_HEARTBEAT_URL) — во ВСЕХ ролях: он
        # единственный сигнал, который ловит смерть процесса целиком. Без
        # переменной не запускается (services/observability.py).
        if _observability.heartbeat_url():
            _spawn(_web_resilient("uptime_heartbeat", _observability.run_heartbeat, pool, http))
        # Сторож ЗАВИСШИХ сервисов: присмотр лечит падение, а повисший проход
        # (ожидание без потолка) снаружи неотличим от работающего. Раз в минуту
        # смотрит, на чём стоит каждый сервис; 15 минут на одном ожидании —
        # админу и перезапуск прохода (порог: INFRAGRAM_SERVICE_STALL_S).
        _spawn(_web_resilient(
            "service_stall_watch", service_supervisor.run_stall_watch, _svc_alert))

        from services import replica_guard as _rguard
        _spawn(_web_resilient(
            "replica_guard", _rguard.run_heartbeat_loop, pool, op_worker._WORKER_ID, _ROLE))

        _spawn(_resilient("scheduler", scheduler.run, pool, http))
        _spawn(
            _resilient("auto_responder", auto_responder.run, pool, http, bot)
        )
        _spawn(_resilient("relay", relay_service.run, pool, http))
        _spawn(_resilient("funnel_runner", funnel_runner.run, pool, http))
        # Исполнитель сценариев: шаги, кнопки-ветки, вопросы, счета; запуск
        # по событиям шины automation_events.
        from services import workflow_runtime as _wf_runtime
        _spawn(_resilient("workflow_runtime", _wf_runtime.run, pool, http, bot))
        # Исполнитель цепочек «🧩 Конструктора» (схемы из узлов, как в n8n).
        from services import flow_runtime as _flow_runtime
        _spawn(_resilient("flow_runtime", _flow_runtime.run, pool, http, bot))
        _spawn(_resilient("keyword_watcher", keyword_watcher.run, pool, bot))
        # Сметатель капчи «Модератора чатов»: кикает новичков, не прошедших
        # проверку «Я не бот» к дедлайну.
        _spawn(_resilient("chat_guard_runner", chat_guard_runner.run, pool, bot))
        # Расписание ИИ-менеджера сообществ: дайджесты из данных сообщества.
        from services import community_ai
        _spawn(_resilient("community_ai", community_ai.run_loop, pool))
        # Сторож «Хранилища»: замечает, что бизнес-подключение тихо отвалилось,
        # и один раз предупреждает владельца в ЛС (иначе узнаёт, только зайдя в архив).
        from services import vault_watchdog
        _spawn(_resilient("vault_watchdog", vault_watchdog.run, pool, bot))
        # Бизнес-бот аккаунтов флота заживает сам: повтор после паузы Telegram,
        # карантина и сбоя, и после включения бизнес-режима у бота
        # (services/account_business_bot.run).
        from services import account_business_bot
        _spawn(_resilient("business_bot_sweep", account_business_bot.run, pool, bot))
        # Напоминания новичку «подключите Хранилище диалогов» — ровно два, на
        # второй и седьмой день, пока не подключено (services/vault_nudge.py).
        from services import vault_nudge
        _spawn(_resilient("vault_nudge", vault_nudge.run, pool, bot))
        # Сторож прокси: фоновой проверки не было вовсе — is_alive обновлялся
        # только вручную, и молча умерший прокси продолжал раздавать аккаунтам
        # сетевые ошибки. Снаружи это выглядит как «сломались аккаунты».
        from services import proxy_watchdog
        _spawn(_resilient("proxy_watchdog", proxy_watchdog.run, pool, bot))
        # «Нотариус»: панель наблюдателей ведёт хронологию купленных размещений.
        # Наблюдение пассивное (чтение одного поста), поэтому флот от него не
        # изнашивается — цикл может работать постоянно.
        from services import notary_observer
        _spawn(_resilient("notary_observer", notary_observer.run, pool, bot))
        # Пульс организма: сердцебиение — смотрит на мир владельца и проактивно
        # подсказывает срочное в ЛС (с кулдауном). Система «живёт» между сессиями.
        from services.organism import runner as organism_runner
        _spawn(_resilient("organism_runner", organism_runner.run, pool, bot))
        # Виртуальный администратор каналов: сам ведёт каналы, где его поставили
        # (профиль, контент-план, посты, статистика, отчёт) — без участия владельца.
        from services import channel_admin_runner
        _spawn(_resilient("channel_admin_runner", channel_admin_runner.run, pool, bot))
        # Telegram Behavior Radar: сводки о поведении самого Telegram для канала
        # сообщества (services/telegram_radar). Без TELEGRAM_RADAR_ENABLED только спит.
        from services import telegram_radar
        _spawn(_resilient("telegram_radar", telegram_radar.run, pool, bot))
        # Ферма отлёжки: сама ставит в очередь создание, отлёжку и выдачу
        # ресурсов (services/resource_farm_runner) — в Telegram не ходит.
        from services import resource_farm_runner
        _spawn(_resilient("resource_farm_runner", resource_farm_runner.run, pool, bot))
        # Автономный разработчик: сам выбирает, что улучшить, пишет правку и
        # открывает черновой PR (services/autodev.py). Без AUTODEV_ENABLED=1
        # и токена GitHub только спит; в прод-ветку не пишет никогда.
        from services import autodev
        _spawn(_resilient("autodev", autodev.run, pool, bot))
        _spawn(
            _resilient("payment_checker", payment_checker.run, pool, http, bot)
        )
        _spawn(
            _resilient("ranking_checker", ranking_checker.run, pool, bot)
        )
        _spawn(
            _resilient(
                "search_observer", search_observer.run_confirmation_loop, pool, bot
            )
        )
        _spawn(
            _resilient("account_monitor", account_monitor.run, pool, bot)
        )
        _spawn(_resilient("trust_engine", trust_engine.run, pool, bot))
        # Сводка за тихие часы: придержанное ночью уходит одним сообщением.
        from services import quiet_hours as _quiet_hours
        _spawn(_resilient("quiet_hours", _quiet_hours.run, pool, bot))
        # Очередь доставки: уведомление, которое Telegram не принял с первых
        # попыток, повторяется до суток, а не пропадает (services/notify_outbox).
        from services import notify_outbox as _notify_outbox
        _spawn(_resilient("notify_outbox", _notify_outbox.run, pool, bot))
        from services import crm_inbound_worker as _crm_inbound_worker
        _spawn(_resilient("crm_inbound_alerts", _crm_inbound_worker.run_owner_alerts, pool, bot))
        # Напоминания CRM из карточки клиента — сообщением владельцу в срок.
        from services import crm_reminders as _crm_reminders
        _spawn(_resilient("crm_reminders", _crm_reminders.run, pool, bot))
        # Реестр обещаний CRM: разбор свежих диалогов бота и наши просроченные
        # обещания владельцу (services/crm_promises).
        from services import crm_promises as _crm_promises
        _spawn(_resilient("crm_promises", _crm_promises.run, pool, bot))
        # Утренний план CRM в 9 утра по поясу владельца (services/crm_morning_plan).
        from services import crm_morning_plan as _crm_morning_plan
        _spawn(_resilient("crm_morning_plan", _crm_morning_plan.run, pool, bot))
        # Гарантия ответа: клиент ждёт дольше срока → напоминание (services/crm_reply_timer).
        from services import crm_reply_timer as _crm_reply_timer
        _spawn(_resilient("crm_reply_timer", _crm_reply_timer.run, pool, bot))
        # Поручение покупателя: сеть сама ищет и пишет тому, кто просил
        # (services/buyer_errand).
        from services import buyer_errand as _buyer_errand
        _spawn(_resilient("buyer_errand", _buyer_errand.run, pool, bot))
        # Общий список покупок: к пунктам сами подбираются продавцы сети
        # (services/family_list).
        from services import family_list as _family_list
        _spawn(_resilient("family_list", _family_list.run, pool, bot))
        # Карта спроса сети: новым продавцам — что искали и не нашли
        # (services/demand_map).
        from services import demand_map as _demand_map
        _spawn(_resilient("demand_map", _demand_map.run, pool, bot))
        # Вечерняя распродажа остатков: предложение тем, кто сам искал
        # (services/evening_sale).
        from services import evening_sale as _evening_sale
        _spawn(_resilient("evening_sale", _evening_sale.run, pool, bot))
        # Самые дорогие минуты: напоминание владельцу о ждущем клиенте
        # (services/money_queue).
        from services import money_queue as _money_queue
        _spawn(_resilient("money_queue", _money_queue.run, pool, bot))
        # Подготовленное второе касание: раскладывает карточки владельцу
        # (services/second_touch).
        from services import second_touch as _second_touch
        _spawn(_resilient("second_touch", _second_touch.run, pool, bot))
        # Сторож подключений: порванная связь находится до того, как клиент
        # останется без ответа (services/link_watch).
        from services import link_watch as _link_watch
        _spawn(_resilient("link_watch", _link_watch.run, pool, bot))
        # Продажи обратно в рекламу: только тем, кто задал адрес отчёта
        # (services/ad_conversions).
        from services import ad_conversions as _ad_conversions
        _spawn(_resilient("ad_conversions", _ad_conversions.run, pool, bot))
        # «Совет директоров»: недельная сводка CRM в понедельник (services/crm_weekly).
        from services import crm_weekly as _crm_weekly
        _spawn(_resilient("crm_weekly", _crm_weekly.run, pool, bot))
        # После покупки: сигнал о недовольном клиенте (services/crm_aftercare).
        from services import crm_aftercare as _crm_aftercare
        _spawn(_resilient("crm_aftercare", _crm_aftercare.run, pool, bot))
        # Жизненные поводы: даты, которые клиент назвал сам (services/crm_life_events).
        from services import crm_life_events as _crm_life
        _spawn(_resilient("crm_life_events", _crm_life.run, pool, bot))
        # Книга продаж за месяц, черновик для бухгалтера (services/crm_sales_book).
        from services import crm_sales_book as _crm_book
        _spawn(_resilient("crm_sales_book", _crm_book.run, pool, bot))
        # Разведка рекламы: каналы на разведке пересканируются раз в сутки.
        from services import ad_intel_refresher as _ad_intel_refresher
        _spawn(_resilient("ad_intel_refresher", _ad_intel_refresher.run, pool, bot))
        # Новая версия Bot API — сразу админам: HTML-виджеты (HTMLBubbles) уже
        # в приложениях, но API для их отправки ещё не опубликован.
        from services import telegram_updates_watch as _tg_updates
        _spawn(_resilient("telegram_updates_watch", _tg_updates.run, pool, bot))
        # Самопиар: автопоказ кампаний новым подписчикам (раз в N дней).
        from services import self_promo as _self_promo
        _spawn(_resilient("self_promo_auto", _self_promo.run, pool))
        _spawn(
            _resilient("shadowban_monitor", shadowban_monitor.run, pool, bot)
        )
        _spawn(_resilient("op_worker", op_worker.run, pool, bot))
        # «Держать в сети» по режимам владельца — в том же процессе, что и
        # op_worker: общее подключение аккаунта живёт в процессе.
        from services import keep_online as _keep_online
        _spawn(_resilient("keep_online", _keep_online.run, pool, bot))
        _spawn(
            _resilient("behavioral_engine", behavioral_engine.run, pool, bot)
        )
        _spawn(
            # bot нужен циклу, чтобы сообщать о планах, которые он останавливает
            # сам (бан/спам-блок/длинный flood) — раньше это было немым.
            _resilient("account_warmer", account_warmer.run_warmup_loop, pool, 1, bot)
        )
        _spawn(
            _resilient("account_health", account_health.run_health_check_loop, pool)
        )
        # Авто-реабилитация ограниченных аккаунтов: спам-блок → тихий прогрев →
        # перепроверка → возврат в строй (иначе аккаунт замирал навсегда).
        from services import account_rehab
        _spawn(
            # bot нужен циклу, чтобы сообщать об итоге: вернувшийся аккаунт
            # иначе будет списан, а застрявший — вечно ждать разбора.
            _resilient("account_rehab", account_rehab.run_rehab_loop, pool, bot)
        )
        # Автобэкап БД во внешнее хранилище (Telegram). После инцидента с потерей
        # эфемерной базы: система сама регулярно снимает дамп и кладёт его ЗА
        # пределы Railway, чтобы потеря тома/проекта не была фатальной.
        from services import db_backup
        _spawn(
            _resilient("db_backup", db_backup.run_backup_loop, pool, bot)
        )
        _spawn(
            _resilient("activity_engine", activity_engine.run_activity_loop, pool)
        )
        # payment_webhook already started via _web_resilient above (no stagger)
        _spawn(_resilient("task_registry", task_registry.run_cleanup_loop))
        # Сессии админки живут в БД (schema_v181); процесс держит лишь кэш —
        # обновляем, чтобы вход в одном процессе был виден остальным.
        #
        # Обновление идёт ЧЕРЕЗ _web_resilient, а не _resilient: гейт роли
        # выключает фоновые циклы в роли web, а решение о доступе принимает
        # именно web-процесс — _is_admin мини-аппа и проверка тарифа читают
        # этот самый кэш. С гейтом кэш в web оставался пустым НАВСЕГДА: вошедший
        # по секретной фразе админ не получал прав в мини-аппе вообще, работали
        # только постоянные ADMIN_IDS из окружения. Это не фоновая работа, а
        # источник прав для обслуживания запросов.
        from bot.handlers.admin import run_session_admin_refresh
        _spawn(_web_resilient("session_admin_refresh", run_session_admin_refresh, pool))
        # proxy_scraper (бесплатный публичный пул) УДАЛЁН: пул нестабилен и блокировал
        # работу. Транспорт — прокси пользователя или прямой host-IP; CF/IPv6 opt-in.
        _spawn(_resilient("activity_logger", activity_logger.run, pool))
        _spawn(_resilient("drift_detector", drift_detector.run, pool, bot))
        # Плановая проверка ограничений: скрытие из поиска и блокировку бота
        # видно только снаружи, сверка каналов их не видит (tg_block_watch).
        from services import tg_block_watch as _tg_block_watch
        _spawn(_resilient("tg_block_checks", _tg_block_watch.run_scheduled_checks, pool))
        # Витрина: открывает следующую порцию мест в боевой канал. Без цикла
        # буфер отдал бы только первую волну и замер — люди копятся, а войти
        # некуда.
        from services import showcase_layer as _showcase_layer
        _spawn(
            _resilient("showcase_waves", _showcase_layer.run, pool, bot))
        _spawn(
            _resilient("ecosystem_auto_management", ecosystem_brain.run_auto_management, pool, bot)
        )
        _spawn(
            _resilient("infra_memory", infra_memory.run_flush_loop, pool)
        )
        # Темп флота и выученная осторожность аккаунтов — в базе, общие для
        # всех процессов и переживающие деплой (services/pacing_store.py).
        from services import pacing_store as _pacing_store
        _spawn(
            _resilient("pacing_store", _pacing_store.run_sync_loop, pool,
                       op_worker._WORKER_ID)
        )
        _spawn(
            _resilient("infra_copilot", infra_copilot.run_copilot_loop, pool, bot)
        )
        _spawn(
            _resilient(
                "ecosystem_copilot",
                ecosystem_copilot.run_ecosystem_copilot_loop,
                pool,
                bot,
            )
        )
        _spawn(_resilient("db_maintenance", db_maintenance.run, pool))
        _spawn(
            _resilient("recovery_engine", recovery_engine.run_recovery_loop, pool, bot)
        )
        _spawn(
            _resilient("anomaly_detector", anomaly_detector.run_anomaly_loop, pool, bot)
        )
        # Исходящие вебхуки и лента событий в Google Sheets (schema_v262):
        # раскладывает события по получателям и доставляет с повторами.
        from services import webhooks as _webhooks
        _spawn(_resilient("webhooks", _webhooks.run, pool))
        from services import follow_checker as _follow_checker
        _spawn(
            _resilient("follow_checker", _follow_checker.run_follow_checker, pool, bot)
        )
        _spawn(
            _resilient("promo_scheduler", promo_scheduler.run, pool, bot)
        )
        _spawn(
            _resilient("ghost_engine", ghost_engine.run, pool, bot)
        )
        _spawn(
            _resilient("audience_listener", audience_listener.run, pool, bot)
        )
        _spawn(
            _resilient("chat_warmup", chat_warmup.run, pool, bot)
        )
        _spawn(
            _resilient("content_mesh", content_mesh.run, pool, bot)
        )
        _spawn(
            _resilient("auto_funnel", auto_funnel_svc.run, pool, bot)
        )
        _spawn(
            _resilient("physics_engine", physics_engine.run, pool, bot)
        )
        _spawn(
            _resilient("graph_engine", graph_engine.run, pool, bot)
        )
        _spawn(
            _resilient("narrative_engine", narrative_engine.run, pool, bot)
        )
        from services import account_shield as _account_shield
        from services import stars_optimizer as _stars_optimizer
        from services import audience_dna as _audience_dna
        _spawn(_resilient("account_shield", _account_shield.run, pool, bot))
        _spawn(_resilient("stars_optimizer", _stars_optimizer.run, pool, bot))
        _spawn(_resilient("audience_dna", _audience_dna.run, pool, bot))
        from services import cf_pool_manager as _cf_pool_manager
        _spawn(_resilient("cf_pool_monitor", _cf_pool_manager.run, pool, bot))
        # Ban Weather, Фаза 1 (schema_v146). Триггер БД trg_immunity_capture_status
        # пишет КАЖДУЮ смену acc_status в account_status_events с самого развёртывания
        # схемы, но обработчик никогда не запускался: processed_at оставался NULL
        # навсегда, автопсий не появлялось, а таблица росла. Движок готов и покрыт
        # тестами — ему не хватало ровно этой строки. Fail-soft по устройству:
        # сбой обработки одного события не роняет цикл и не влияет на операции.
        from services import immunity_engine as _immunity_engine
        _spawn(_resilient("immunity_engine", _immunity_engine.start, pool))
        # Докатить рассылки, оборванные предыдущим рестартом (status running/pending).
        # broadcaster.run пропускает уже доставленных через delivery log — без дублей.
        from services import broadcaster as _broadcaster
        _spawn(_broadcaster.resume_interrupted(pool), name="resume_interrupted")
        # Session Health Monitor — проверка сессий каждые 6 часов
        from services.account_manager import run_session_health_monitor
        _spawn(_resilient("session_health_monitor", run_session_health_monitor, pool, bot))
        from services.owner_telegram_guard import run_watch as run_owner_telegram_watch
        _spawn(_resilient("owner_telegram_watch", run_owner_telegram_watch, pool, bot))
        # Запасной ключ: поднять аккаунт, чей основной сеанс умер (session_watch).
        from services.session_watch import run_reserve_keeper
        _spawn(_resilient("reserve_keeper", run_reserve_keeper, pool, bot))
        # Pool Monitor — проверка пула соединений каждые 5 минут
        from database.db import run_pool_monitor
        _spawn(_resilient("pool_monitor", run_pool_monitor, pool))
        log.info("TG Manager started")
        # Стартовая куча живёт до конца процесса: убираем её из обхода
        # сборщика мусора, иначе каждая полная сборка останавливает бот и
        # мини-апп на 150–250 мс (services/gc_tuning.py).
        from services.gc_tuning import freeze_startup_heap
        freeze_startup_heap()

        # ── Webhook or long-polling ───────────────────────────────────────────
        if _ROLE == "worker":
            # Воркер НЕ забирает апдейты: два процесса на одном getUpdates
            # отбирали бы их друг у друга (Telegram отдаёт апдейт ровно одному),
            # и бот отвечал бы через раз. Держим процесс живым — работу делают
            # фоновые циклы. Вебхук воркер тоже не ставит: апдейты принимает
            # веб, и боты-зеркала живут там же (ROADMAP R2).
            log.info("ROLE=worker: поллинг не запускаю, работают фоновые циклы")
            while True:
                await asyncio.sleep(3600)
        elif _webhook_url:
            # Webhook handler уже зарегистрирован на payment_webhook сервере (выше).
            # Просто подключаемся к Telegram и ждём — никакого отдельного сервера.
            await bot.set_webhook(
                _webhook_url,
                allowed_updates=_allowed_updates,
                # Без секрета POST /webhook принимал поддельные апдейты от
                # кого угодно — с любым from.id, включая id админа.
                secret_token=main_webhook_secret(BOT_TOKEN),
                # Накопленное за перезапуск НЕ выбрасываем: это сообщения и
                # нажатия живых людей (bot/middlewares/stale_update.py).
                drop_pending_updates=False,
            )
            log.info("Webhook mode: %s (handler on shared HTTP server)", _webhook_url)
            # Боты-зеркала: тот же Dispatcher, через long-poll каждого зеркала —
            # полностью идентичный бот, а не только кнопка «открыть панель».
            from services import mirror_runtime as _mirror_rt
            _spawn(_resilient("mirror_runtime", _mirror_rt.run,
                              pool, dp, http, bot, _allowed_updates, updates=True))
            # Вебхук на остановке НЕ снимаем. Деплой поднимает новый контейнер
            # раньше, чем гасит старый, и новый уже поставил вебхук на себя.
            # delete_webhook из старого снимал ЕГО — и бот глох до следующего
            # деплоя: апдейты копились у Telegram, забирать их было некому.
            await asyncio.Event().wait()
        else:
            # ПОЛЛИНГ ПЕРЕЗАПУСКАЕМ, А НЕ ПАДАЕМ ВМЕСТЕ С НИМ.
            #
            # Это был последний голый `await` в процессе: любая ошибка сети или
            # ответ Telegram 429/5xx поднимала исключение и завершала процесс —
            # ВМЕСТЕ с уже поднятым HTTP-сервером, то есть с мини-аппом и всем
            # API. Дальше restartPolicyMaxRetries=10 (railway.json): десять
            # падений подряд — и платформа перестаёт перезапускать сервис.
            # Недоступность Telegram на пару минут превращалась в бессрочно
            # лежащее приложение, хотя ни одна его часть не сломана.
            #
            # Все остальные подсистемы давно живут под присмотром (_resilient,
            # _web_resilient); поллинг оставался единственным исключением.
            #
            from services import mirror_runtime as _mirror_rt
            from services.telegram_polling_lease import run_exclusive_polling

            async def _poll_owned_replica():
                # Mirrors share the lifetime of the main polling lease.
                mirror_task = _spawn(_resilient("mirror_runtime", _mirror_rt.run,
                                               pool, dp, http, bot, _allowed_updates,
                                               updates=True))
                try:
                    await dp.start_polling(
                        bot,
                        pool=pool,
                        http=http,
                        polling_timeout=30,
                        allowed_updates=_allowed_updates,
                        # Our SIGTERM unwinds worker and database resources.
                        # Keep the bot session usable after a lease handover.
                        handle_signals=False,
                        close_bot_session=False,
                    )
                finally:
                    mirror_task.cancel()
                    await asyncio.gather(mirror_task, return_exceptions=True)

            _poll_fail = 0
            while True:
                try:
                    await run_exclusive_polling(pool, bot.id, _poll_owned_replica, dp.stop_polling)
                    log.info("Поллинг остановлен штатно — завершаем процесс")
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as _pe:
                    _poll_fail += 1
                    _delay = min(5 * _poll_fail, 60)
                    log.error(
                        "Поллинг Telegram упал (%s) — перезапуск через %dс "
                        "(попытка %d). HTTP-сервер и мини-апп продолжают работать.",
                        _pe, _delay, _poll_fail, exc_info=True,
                    )
                    await asyncio.sleep(_delay)
    finally:
        # Cancellation of one awaited phase must not silently skip the others.
        # Do not restart the interrupted phase or report it as drained.
        entering = sys.exception()
        interrupted = entering if isinstance(entering, asyncio.CancelledError) else None
        # Сначала — корректно свернуть воркер операций, и только потом закрывать
        # пул. Обратный порядок означал бы, что уборка (возврат операций в
        # очередь и снятие аренды аккаунтов) идёт по уже закрытому пулу, то есть
        # не идёт вовсе: после каждого деплоя флот оставался занятым до
        # истечения TTL аренды, а живые операции теряли бюджет живучести.
        try:
            # bot — чтобы последние защитные тревоги успели уехать владельцу
            await op_worker.shutdown(pool, bot=bot)
        except asyncio.CancelledError as exc:
            if interrupted is None:
                interrupted = exc
            _shutdown_warning("Сворачивание воркера прервано отменой")
        except Exception as exc:
            _shutdown_warning("Корректная остановка воркера операций не удалась (%s)", type(exc).__name__)
        # Затем — фоновые циклы: их уборка на отмене (финальная запись памяти
        # аккаунтов, последний обмен темпом) обязана пройти ПО ЖИВОМУ пулу.
        # Без этого шага их гасил только `asyncio.run` в самом конце, когда
        # пул уже закрыт, и записи падали молча. См. _stop_background_loops.
        try:
            await _stop_background_loops()
        except asyncio.CancelledError as exc:
            if interrupted is None:
                interrupted = exc
            _shutdown_warning("Остановка фоновых циклов прервана отменой")
        except Exception as exc:
            _shutdown_warning("Остановка фоновых циклов не удалась (%s)", type(exc).__name__)
        # Затем — фоновые записи, запущенные через spawn (телеметрия физики,
        # журнал соответствия, конверсии). Удержание ссылки спасает их от
        # сборщика мусора, но не от конца процесса: без ожидания они умирали
        # на полпути («Task was destroyed but it is pending!»), а закрытый
        # поверх них пул ронял их запросы. Ждём коротко и до pool.close().
        try:
            await bg_tasks.drain(5.0)
        except asyncio.CancelledError as exc:
            if interrupted is None:
                interrupted = exc
            _shutdown_warning("Сворачивание фоновых записей прервано отменой")
        except Exception as exc:
            _shutdown_warning("Сворачивание фоновых записей не удалось (%s)", type(exc).__name__)
        try:
            await _close_runtime_resources(pool, http, bot)
        except asyncio.CancelledError:
            if interrupted is None:
                raise
        except Exception as exc:
            if interrupted is None:
                raise
            _shutdown_warning("Ошибка закрытия ресурсов после отмены (%s)", type(exc).__name__)
        if interrupted is not None:
            raise interrupted


if __name__ == "__main__":
    from core.runtime import shutdown

    # Контейнеры (Railway, Docker, k8s) при рестарте/деплое шлют SIGTERM.
    # Сигнал обрабатывает цикл событий и отменяет ТОЛЬКО главную задачу: её
    # finally сворачивает воркер операций (op_worker.shutdown даёт текущим
    # шагам доработать grace_s), фоновые циклы и пул по порядку. Прежний
    # KeyboardInterrupt из обработчика сигнала заставлял asyncio.run отменить
    # все задачи разом ещё до уборки — см. core/runtime/shutdown.py.
    if shutdown.run(main):
        logging.getLogger(__name__).info("Получен сигнал остановки — завершились штатно")
