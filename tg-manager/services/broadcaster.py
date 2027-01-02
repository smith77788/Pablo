"""Background broadcast runner with rate-limiting and progress tracking.

Handles sending broadcast messages to multiple users with:
  - Rate limiting (configurable delay between messages)
  - Progress tracking and status updates
  - Template placeholder rendering
  - Content safety checks
  - Input validation and injection protection

Usage:
    from services.broadcaster import run, resume_interrupted

    # Resume broadcasts interrupted by previous restart
    await resume_interrupted(pool)

    # Start the background broadcast runner
    await run(pool, http, bot)
"""

from __future__ import annotations
import asyncio
import json
import logging
import re
import time
from datetime import datetime

import aiohttp
import asyncpg
from database import db
from services import flood_sleep
from services import op_status
from services import bot_api
from services import brand_injection
from services import content_safety
from services.cache import TTLCache
from services.logger import log_exc_swallow
from services.security import (
    escape_html,
    validate_string,
    validate_bot_token,
)
from config import BROADCAST_DELAY

from bot.utils.template_validator import replace_placeholders

logger = logging.getLogger(__name__)


def _note_write_cancelled(where: str, ctx: str, lost: str) -> None:
    """Отмена съела защитную запись. Разбор и счётчик — у общей двери.

    Писатели защиты ловят `except Exception`, а `asyncio.CancelledError` с
    Python 3.8 не `Exception`: отмена проходила сквозь них без следа, и слепы
    они оказывались ровно к нашим собственным остановкам (деплой, передача
    очереди другому процессу). Отмену вызывающий обязан пробросить сразу
    после этого вызова.
    """
    try:
        from services import metrics as _m

        _m.note_write_cancelled(__name__, where, ctx, lost)
    except Exception:
        pass

# broadcast_id → asyncio.Task, for optional cancellation
_running: dict[int, asyncio.Task] = {}

# Telegram group/channel rate limit: 20 messages/minute = 3 seconds between sends.
# Private users follow the global 30 msg/s limit (BROADCAST_DELAY covers that).
# Any chat_id < 0 is a group/channel.
_GROUP_DELAY = 3.0

# Как часто рассылка переспрашивает БАЗУ, не остановил ли её владелец. Чаще
# смысла нет: один запрос на 5 секунд против десятков сообщений в секунду.
_STOP_CHECK_TTL_S = 5.0
# Сколько отправок ПОДРЯД может упасть исключением, прежде чем считать, что
# сломано у нас (сессия, шлюз), а не у отдельных получателей. Одиночный сбой
# — недоставка одному человеку, а не конец рассылки.
_MAX_CONSECUTIVE_SEND_ERRORS = 20

# ── Кэш результатов рассылок (TTL 5 мин) ──────────────────────────────────────
_broadcast_result_cache = TTLCache(default_ttl=300.0, max_size=500)
# bot_id → timestamp — кэш проверки is_free_tier (TTL 10 мин)
_bot_tier_cache: dict[int, tuple[bool, float]] = {}
_BOT_TIER_TTL = 600.0
# Кэш user_map для placeholder-рендеринга по bot_id (TTL 2 мин)
# Паузы между попытками проверки токена перед рассылкой: сбой связи с
# Telegram на старте рассылки обычно короче минуты.
_PREFLIGHT_PAUSES_S = (5.0, 20.0, 0.0)
# Если Telegram не ответил и после них — рассылка ЖДЁТ в своём процессе и
# проверяет снова по этим паузам (в сумме ~6 часов), а не до следующего
# перезапуска процесса. Раньше «рассылка продолжится автоматически» значило
# «на ближайшем деплое»: без деплоя рассылка висела в 'running' сутками, хотя
# Telegram ожил через пять минут.
_OUTAGE_RECHECK_S = (60.0, 120.0, 300.0, 600.0, 900.0, 1800.0, 1800.0,
                     3600.0, 3600.0, 3600.0, 3600.0)
_user_map_cache = TTLCache(default_ttl=120.0, max_size=2000)


def _reliability_metric(name: str, value: float = 1.0, **labels) -> None:
    """Счётчик механизма надёжности. Никогда не бросает и ничего не ждёт.

    Такой же, как в исполнителе операций и в движке ЛС: сбой защитного чтения
    или записи виден на графике, а не только в логах, которые читают после
    жалобы владельца.
    """
    try:
        from services import metrics as _m

        _m.inc(name, {k: str(v) for k, v in labels.items() if v is not None}, value)
    except Exception:
        pass


# Категория недоставки (bot_api.classify_send_error) → как её назвать владельцу.
_CATEGORY_LABELS = {
    "blocked": "заблокировали бота",
    "deactivated": "удалили аккаунт",
    "not_started": "не запускали бота",
    "unauthorized": "токен бота отозван",
    "unavailable": "Telegram не ответил",
    "bad_request": "ошибка в тексте или кнопках",
    "flood": "лимит Telegram",
    "other": "другое",
}
# Категория недоставки → код итога строки журнала операции (outcome_codes).
_CATEGORY_OUTCOMES = {
    "blocked": "bot_blocked",
    "deactivated": "user_deactivated",
    "not_started": "bot_not_started",
    "flood": "flood_wait",
}


def journal_row(op_id: int, step: int, uid: int, delivered: bool,
                category: str = "") -> tuple:
    """Строка журнала операции по одному подписчику. ЧИСТАЯ.

    (op_id, step_num, target, status, message, outcome) для INSERT в
    operation_log: карточка операции и отчёт о сбоях видят исход каждого
    подписчика и его причину, а не только сводку рассылки."""
    if delivered:
        return (op_id, step, str(uid), "ok", "доставлено", "ok")
    cat = category or "other"
    return (op_id, step, str(uid), "error", _CATEGORY_LABELS.get(cat, _CATEGORY_LABELS["other"]),
            _CATEGORY_OUTCOMES.get(cat, "error"))


NOTE_TOKEN_REVOKED = "Токен бота отозван — подключите бота заново"
NOTE_TELEGRAM_DOWN = ("Telegram не ответил на проверке бота — рассылка продолжится "
                      "автоматически")


def status_note(final_status: str, failed: int, err_cats: dict,
                aborted_reason: str = "") -> str | None:
    """Причина исхода рассылки по-русски для владельца. ЧИСТАЯ.

    Раньше «Ошибка» и «0 / 1 000» приходили без объяснения: разбивка причин
    была только в логе сервера. None — пояснять нечего (всё дошло)."""
    parts = []
    if aborted_reason:
        parts.append(aborted_reason[:1].upper() + aborted_reason[1:]
                     if aborted_reason.startswith("остановлена")
                     else f"Остановлена: {aborted_reason}")
    if failed and err_cats:
        top = sorted(err_cats.items(), key=lambda kv: (-kv[1], kv[0]))[:4]
        parts.append("Не доставлено: " + ", ".join(
            f"{_CATEGORY_LABELS.get(k, k)} — {v}" for k, v in top))
    if not parts and final_status == "failed":
        parts.append("Не отправлено ни одного сообщения")
    return "; ".join(parts) or None


async def _set_note(pool, broadcast_id: int, note: str | None) -> None:
    """Записать причину; сбой записи — не повод ронять рассылку."""
    try:
        await db.set_broadcast_note(pool, broadcast_id, note)
    except Exception:
        logger.debug("Broadcast %d: причина не записана", broadcast_id, exc_info=True)


# Остаток вида {{ЧТО_ТО}} после всех подстановок.
_LEFTOVER_PLACEHOLDER = re.compile(r"\{\{\w+\}\}")


def _render_for_user(text: str, user_info: dict, bot_name: str = "") -> str:
    """Render {{PLACEHOLDER}} tokens for a specific user."""
    if not text or "{{" not in text:
        return text
    username = user_info.get("username", "") or ""
    first_name = user_info.get("first_name", "") or ""
    last_name = user_info.get("last_name", "") or ""
    # Время ПОЛУЧАТЕЛЯ, а не сервера (сервер живёт в UTC).
    from services import recipient_time
    now = recipient_time.now_for(user_info.get("fields") if isinstance(
        user_info.get("fields"), dict) else None, user_info.get("language_code"))
    values = {
        "USERNAME": f"@{username}" if username else first_name,
        "FIRST_NAME": first_name,
        "LAST_NAME": last_name,
        "FULL_NAME": f"{first_name} {last_name}".strip(),
        "BOT_NAME": bot_name,
        "DATE": now.strftime("%d.%m.%Y"),
        "DATE_SHORT": now.strftime("%d.%m"),
        "TIME": now.strftime("%H:%M"),
    }
    # Поля самого подписчика (`bot_users.fields`) — их пишет автоматизация
    # (город, источник, что угодно по сценарию), и подстановка их НЕ ЗНАЛА:
    # `{{CITY}}` уходил живому человеку буквально, двумя фигурными скобками.
    # Свои поля не перебивают системные имена выше: иначе поле «FIRST_NAME»
    # из сценария молча заменило бы настоящее имя получателя.
    own = user_info.get("fields")
    if isinstance(own, dict):
        for k, v in own.items():
            key = str(k).strip().upper()
            if not key or key in values or not re.fullmatch(r"\w+", key, re.ASCII):
                continue
            if isinstance(v, (str, int, float)) and not isinstance(v, bool):
                values[key] = str(v)[:200]
    text = replace_placeholders(text, values)
    # Что не подставилось — УБИРАЕМ. Оставлять «{{CITY}}» в сообщении живому
    # человеку хуже пустого места: это выглядит как сломанный бот, а
    # предупреждение об этом экран показывает ещё до отправки.
    return _LEFTOVER_PLACEHOLDER.sub("", text)


async def _load_user_map(pool, bot_id: int, user_ids) -> dict[int, dict]:
    """Имена, язык и поля получателей рассылки для подстановок {{...}}.

    Кэш на бота (две минуты) — между рассылками одного бота подряд."""
    _um_cache_key = f"um:{bot_id}"
    _um_cached = _user_map_cache.get(_um_cache_key) or {}
    # В кэше — те, кого уже загружали для ЭТОГО бота (прошлые рассылки
    # шли по своим аудиториям). Раньше кэш считался «полным набором»:
    # если хоть один получатель в нём был, остальных не догружали, и
    # вторая рассылка по пересекающейся аудитории подставляла пустые
    # {{FIRST_NAME}} всем, кого первая не задела. Теперь догружаем
    # недостающих и дописываем их в кэш.
    user_map = {uid: _um_cached[uid] for uid in user_ids if uid in _um_cached}
    missing = [uid for uid in user_ids if uid not in _um_cached]
    if missing:
        rows = await pool.fetch(
            "SELECT user_id, username, first_name, last_name, language_code, "
            "fields FROM bot_users "
            "WHERE bot_id=$1 AND user_id = ANY($2::bigint[])",
            bot_id,
            missing,
        )
        fresh = {}
        for r in rows:
            d = dict(r)
            f = d.get("fields")
            if isinstance(f, str):
                try:
                    f = json.loads(f)
                except (TypeError, ValueError):
                    f = None
            d["fields"] = f if isinstance(f, dict) else None
            fresh[r["user_id"]] = d
        user_map.update(fresh)
        _user_map_cache.set(_um_cache_key, {**_um_cached, **fresh})
    return user_map


async def run(
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession | None,
    broadcast_id: int,
    token: str,
    bot_id: int,
    text: str,
    photo_file_id: str | None = None,
    user_ids: list[int] | None = None,
    buttons: list[dict] | None = None,
    start_delay: float = 0.0,
    silent: bool = False,
    *,
    schedule_creator_id: int | None = None,
    op_id: int | None = None,
) -> None:
    async def _update_progress(sent: int, failed: int, status: str) -> bool:
        if schedule_creator_id is None:
            await db.update_broadcast(pool, broadcast_id, sent, failed, status)
            return True
        # Архивирование или отмена могли произойти после любой проверки
        # допуска. Смена состояния не должна перезапустить эту рассылку.
        result = await pool.execute(
            """UPDATE broadcasts SET sent_count=$2, failed_count=$3, status=$4,
                   finished_at=CASE WHEN $4='running' THEN NULL ELSE NOW() END
                WHERE id=$1 AND status IN ('pending','running')""",
            broadcast_id, sent, failed, status,
        )
        return result == "UPDATE 1"

    # ── Input validation ─────────────────────────────────────────────────────
    if broadcast_id <= 0:
        logger.error("Broadcast run: invalid broadcast_id=%d", broadcast_id)
        return
    # Токен в managed_bots хранится зашифрованным (ENC:…). Часть вызывающих
    # читает его сырым запросом — расшифровываем здесь, на входе, как это делает
    # bot_api.api_url: иначе проверка формата закрывала рассылку failed, не
    # отправив ничего. Для уже расшифрованного токена это без изменений.
    from services.token_vault import decrypt_token
    token = decrypt_token(token or "")
    if not validate_bot_token(token):
        logger.error("Broadcast %d: invalid token format", broadcast_id)
        try:
            await _update_progress(0, 0, "failed")
        except Exception:
            pass
        return
    if bot_id <= 0:
        logger.error("Broadcast %d: invalid bot_id=%d", broadcast_id, bot_id)
        try:
            await _update_progress(0, 0, "failed")
        except Exception:
            pass
        return
    text = validate_string(text, max_len=4096, required=True) or ""
    if not text:
        logger.warning("Broadcast %d: empty text, aborting", broadcast_id)
        try:
            await _update_progress(0, 0, "failed")
        except Exception:
            pass
        return

    # ── Access control: verify bot ownership ──────────────────────────────────
    if schedule_creator_id is None:
        try:
            owner_check = await pool.fetchval(
                "SELECT added_by FROM managed_bots WHERE bot_id=$1 AND is_active=TRUE",
                bot_id,
            )
            if owner_check is None:
                logger.warning("Broadcast %d: bot %d not found or inactive", broadcast_id, bot_id)
                try:
                    await _update_progress(0, 0, "failed")
                except Exception:
                    pass
                return
        except Exception as _e:
            logger.warning("Broadcast %d: ownership check failed: %s", broadcast_id, _e)

    # Stagger start across multiple concurrent broadcasts (e.g. network broadcast)
    # so they don't all hammer Telegram at the same instant.
    if start_delay > 0:
        await asyncio.sleep(start_delay)

    async def _scheduled_state() -> str:
        from services.scheduler import scheduled_bot_state

        return await scheduled_bot_state(pool, schedule_creator_id, bot_id, token)

    if schedule_creator_id is not None:
        try:
            status = await pool.fetchval("SELECT status FROM broadcasts WHERE id=$1", broadcast_id)
            if status not in ("pending", "running"):
                return
            admission = await _scheduled_state()
        except Exception:
            logger.warning("Broadcast %d: не удалось проверить допуск расписания", broadcast_id)
            return
        if admission != "ready":
            await pool.execute(
                """UPDATE broadcasts SET status='cancelled', finished_at=NOW()
                    WHERE id=$1 AND status IN ('pending','running')""", broadcast_id,
            )
            note = ("Доступ создателя расписания к боту отозван" if admission == "cancelled"
                    else "Бот поставлен на паузу или его токен изменился")
            await _set_note(pool, broadcast_id, note)
            return

    # If no session was provided (e.g. called from op_worker where the outer session
    # would already be closed by the time this task runs), create our own.
    _own_session = session is None
    if _own_session:
        session = aiohttp.ClientSession()

    if user_ids is None:
        try:
            user_ids = await db.get_audience_user_ids(pool, bot_id)
        except BaseException:
            if _own_session and session is not None:
                await session.close()
            raise

    # Content safety backstop: ни одна рассылка с запрещённым контентом
    # (CSAM / терроризм) не уходит подписчикам, даже если её создали в обход UI.
    _verdict = content_safety.scan_text(text)
    if _verdict.blocked:
        logger.warning(
            "Broadcast %d BLOCKED by content_safety: category=%s rule=%s",
            broadcast_id,
            _verdict.category,
            _verdict.rule,
        )
        try:
            # Причина в прогрессе: владелец видит, КАКОЕ правило сработало,
            # а не голое «blocked» (паритет с mass_publish #585).
            await _update_progress(0, 0, "blocked: " + content_safety.explain_safe(_verdict.rule))
        except Exception:
            try:
                await _update_progress(0, 0, "failed")
            except Exception as _e:
                logger.debug("Broadcast %d: could not mark blocked: %s", broadcast_id, _e)
        try:
            from services import compliance_engine

            await compliance_engine.record(
                pool, None, None,
                op_type="content_block:broadcast",
                outcome="blocked",
                op_id=broadcast_id,
                params={"category": _verdict.category, "rule": _verdict.rule},
            )
        except Exception:
            log_exc_swallow(logger, "запись блокировки контента в журнал соответствия")
        if _own_session and session is not None:
            await session.close()
        return

    # Pre-flight: verify token is valid before burning through 10k send attempts.
    # Провал — ТОЛЬКО если Telegram прямо сказал, что токена нет. Раньше любой
    # неуспех getMe (сеть, 5xx, флуд) навсегда помечал рассылку 'failed', хотя
    # не отправлено было ничего, — минута недоступности Telegram хоронила её.
    async def _preflight() -> str:
        _st = "transient"
        for _attempt, _pause in enumerate(_PREFLIGHT_PAUSES_S):
            # Удачный getMe — обычный путь; разбор причины неудачи — только когда
            # он не прошёл (второй запрос дешевле ложного провала рассылки).
            _st = ("ok" if await bot_api.get_me(session, token)
                   else await bot_api.token_state(session, token))
            if _st != "transient":
                break
            if _attempt < len(_PREFLIGHT_PAUSES_S) - 1:
                await asyncio.sleep(_pause)
        return _st

    try:
        _state = await _preflight()
        if _state == "transient":
            # Сразу объясняем владельцу, почему рассылка стоит, и ждём здесь
            # же: задача жива, поэтому сопровождающая операция не поднимает
            # вторую копию, а отмена (из этого процесса — снятием задачи, из
            # чужого — строкой в базе) видна между проверками.
            await _set_note(pool, broadcast_id, NOTE_TELEGRAM_DOWN)
            _reliability_metric("infragram_broadcast_outage_waits_total")
            for _wait in _OUTAGE_RECHECK_S:
                await asyncio.sleep(_wait)
                try:
                    _cur = await pool.fetchval(
                        "SELECT status FROM broadcasts WHERE id=$1", broadcast_id)
                except Exception:
                    _cur = "running"  # блип базы — не стоп
                if _cur is not None and _cur not in ("pending", "running"):
                    logger.info("Broadcast %d: снята, пока ждали Telegram (%s)",
                                broadcast_id, _cur)
                    _state = "stopped"
                    break
                _state = await _preflight()
                if _state != "transient":
                    break
            if _state == "ok":
                await _set_note(pool, broadcast_id, None)
                logger.info("Broadcast %d: Telegram ответил — продолжаем", broadcast_id)
    except BaseException:
        if _own_session and session is not None:
            await session.close()
        raise
    if _state == "stopped":
        if _own_session and session is not None:
            await session.close()
        return
    if _state != "ok":
        if _state == "revoked":
            logger.error(
                "Broadcast %d: токен бота отозван (getMe 401/404) — рассылка не идёт",
                broadcast_id,
            )
            try:
                await _update_progress(0, 0, "failed")
            except Exception as _e:
                logger.warning("Broadcast %d: failed to mark failed: %s", broadcast_id, _e)
            await _set_note(pool, broadcast_id, NOTE_TOKEN_REVOKED)
        else:
            # Пояснение уже стоит с первой неудачной проверки.
            # Статус не трогаем: рассылку подберёт докатка прерванных
            # (resume_interrupted) — так же, как при недоступной базе ниже.
            logger.warning(
                "Broadcast %d: Telegram недоступен на проверке токена — рассылка "
                "отложена до докатки, а не помечена провалом",
                broadcast_id,
            )
        if _own_session and session is not None:
            await session.close()
        return

    # Skip users already delivered (supports crash-resume without duplicate sends)
    #
    # Чтение ФЕЙЛИТСЯ ЗАКРЫТО. Раньше сбой базы здесь давал `set()` с подписью
    # «starting fresh», то есть «никому ещё не отправляли» — и докатка
    # оборвавшейся рассылки (а она запускается на КАЖДОМ рестарте процесса,
    # то есть на каждом деплое рабочей ветки) отправляла сообщение ВСЕЙ
    # аудитории второй раз. Это тот же выбор, что у Growth Agent и у инвайта:
    # дедуп необратимого действия читается строго. Блип базы переживаем
    # повторами, а не пустым списком; не прочитался совсем — рассылка остаётся
    # в своём статусе (pending/running) и её подберёт докатка на следующем
    # старте процесса. Отложить рассылку дешевле, чем послать её дважды.
    already_sent: set[int] = set()
    _dedup_read_ok = False
    for _attempt in (1, 2, 3):
        try:
            already_sent = await db.get_broadcast_delivered_ids(pool, broadcast_id)
            _dedup_read_ok = True
            break
        except Exception as _e:
            if _attempt < 3:
                await asyncio.sleep(0.5 * _attempt)
                continue
            logger.error(
                "Рассылка %d: список уже доставленных НЕ прочитался (%s) — "
                "рассылка отложена. Пустой список здесь означал бы «никому ещё "
                "не отправляли», и вся аудитория получила бы сообщение второй раз",
                broadcast_id, _e,
            )
    if not _dedup_read_ok:
        _reliability_metric("infragram_broadcast_dedup_read_failures_total")
        # Своя сессия закрывается на ЭТОМ выходе тоже: раньше каждая рассылка,
        # отложенная из-за недоступной базы, оставляла открытую HTTP-сессию с
        # её пулом соединений — как раз тогда, когда процессу и так плохо.
        if _own_session and session is not None:
            await session.close()
        return

    # Рассылка HTML-виджета (schema_v302): вместо текста каждому уходит ОДИН
    # общий виджет (sendSharedWidget) — у всех получателей один счёт голосов.
    # Признак читается из строки рассылки здесь, а не передаётся аргументом:
    # так его не теряет ни один путь запуска (операция, докатка после
    # рестарта, подъём осиротевшей задачи). И читается строго: не прочитался —
    # рассылка ждёт докатки. Иначе виджетная рассылка ушла бы аудитории
    # подписью «🧩 Виджет: …» обычным текстом.
    widget_id = None
    _widget_read_ok = False
    for _attempt in (1, 2, 3):
        try:
            widget_id = await pool.fetchval(
                "SELECT widget_id FROM broadcasts WHERE id=$1", broadcast_id)
            _widget_read_ok = True
            break
        except asyncpg.UndefinedColumnError:
            # Миграции ещё нет — значит, и виджетных рассылок быть не может.
            _widget_read_ok = True
            break
        except Exception as _e:
            if _attempt < 3:
                await asyncio.sleep(0.5 * _attempt)
                continue
            logger.error("Рассылка %d: признак виджета не прочитался (%s) — "
                         "рассылка отложена до докатки", broadcast_id, _e)
    if not _widget_read_ok:
        if _own_session and session is not None:
            await session.close()
        return

    async def _deliver(uid: int, user_text: str) -> tuple[bool, int | None, str]:
        if widget_id:
            from services import bot_widgets
            return await bot_widgets.send_shared_classified(
                session, token, uid, widget_id, disable_notification=silent)
        if photo_file_id:
            return await bot_api.send_photo_classified(
                session, token, uid, photo_file_id, user_text, buttons=buttons,
                disable_notification=silent)
        return await bot_api.send_message_classified(
            session, token, uid, user_text, buttons=buttons, disable_notification=silent)

    # ОДИН получатель — ОДНО сообщение, и итог считается по ЭТОЙ аудитории.
    #
    # Раньше цикл шёл по `user_ids` как есть, а пропуск смотрел только в
    # журнал прошлых прогонов: получатель, попавший в список дважды (ручной
    # выбор, сегмент), получал сообщение ДВАЖДЫ. А счётчик стартовал с
    # `len(already_sent)` — всех, кому писали в прошлых прогонах, включая тех,
    # кого в аудитории докатки уже нет (заблокировал бота, отписался). Итог
    # сравнивал этот счётчик с размером НОВОЙ аудитории, и рассылка, где пять
    # человек не получили ничего, могла закрыться «done» — пятеро ушедших
    # «закрывали» пятерых недоставленных. Обратный случай тоже был: всё дошло,
    # а статус 'partial', потому что числа не совпали.
    user_ids = list(dict.fromkeys(user_ids or []))
    _audience = set(user_ids)
    _reached: set[int] = already_sent & _audience
    sent = len(_reached)
    failed = 0
    # How often to flush progress to DB so the UI shows real-time progress.
    # 50 means every 50 successful sends we update sent_count in broadcasts table.
    _PROGRESS_FLUSH_INTERVAL = 50
    # Журнал доставок пишется ПОСЛЕ КАЖДОЙ отправки, а не пачками.
    #
    # Пачка по 25 была оптимизацией round-trip'ов, и стоила она дублей: записи
    # 25 доставок жили только в памяти процесса, а рассылка идёт с паузами
    # против лимитов Telegram, то есть десятки секунд. SIGTERM на деплое
    # приходит в это окно штатно, и докатка писала этим людям второй раз,
    # потому что в журнале их не было. Выигрыш был мнимый: одна вставка на
    # отправку — это ~30 запросов в секунду при темпе рассылки, тогда как
    # сама отправка в Telegram на порядок дороже.
    #
    # Окно не закрыто полностью: метка по-прежнему ставится ПОСЛЕ отправки,
    # поэтому обрыв ровно между ответом Telegram и вставкой стоит одного
    # дубля. Полное закрытие — предзапись пачки ДО отправки, как у инвайта, —
    # меняет цену в другую сторону (до пачки подписчиков не получат ничего), и
    # для рассылки бота по своим подписчикам этот обмен не очевиден.
    _delivery_buffer: list[int] = []
    _DELIVERY_FLUSH_INTERVAL = 1
    _since_last_flush = 0
    try:
        started = await _update_progress(sent, 0, "running")
    except Exception as _e:
        logger.warning("Broadcast %d: failed to mark running: %s", broadcast_id, _e)
        started = schedule_creator_id is None
    if not started:
        if _own_session and session is not None:
            await session.close()
        return

    # Brand injection: append @MEXAHI3MBOT promo for free-tier bots (кэшировано)
    _now = time.monotonic()
    _tier_entry = _bot_tier_cache.get(bot_id)
    _is_free = (
        _tier_entry[0]
        if _tier_entry and (_now - _tier_entry[1]) < _BOT_TIER_TTL
        else None
    )
    if _is_free is None:
        try:
            _is_free = await brand_injection.is_free_tier(pool, bot_id)
            _bot_tier_cache[bot_id] = (_is_free, _now)
        except Exception as _bi_err:
            _is_free = False
            logger.debug("Broadcast %d: brand_injection check failed: %s", broadcast_id, _bi_err)
    if _is_free:
        text = brand_injection.add_promo(text, html=True, context="broadcast")

    # Pre-load user data for placeholder rendering if needed (кэшировано по bot_id)
    has_placeholders = "{{" in text
    user_map: dict[int, dict] = {}
    if has_placeholders and user_ids:
        user_map = await _load_user_map(pool, bot_id, user_ids)
    bot_name = ""
    if has_placeholders:
        _bn_key = f"bn:{bot_id}"
        _bn_cached = _broadcast_result_cache.get(_bn_key)
        if _bn_cached is not None:
            bot_name = _bn_cached
        else:
            bot_row = await pool.fetchrow(
                "SELECT username, first_name FROM managed_bots WHERE bot_id=$1", bot_id
            )
            if bot_row:
                bot_name = bot_row.get("username") or bot_row.get("first_name") or ""
            _broadcast_result_cache.set(_bn_key, bot_name)
    user_count = len(user_ids)

    # Вспомогательная функция: батч-сброс буфера доставки в БД
    async def _flush_delivery_buffer() -> None:
        nonlocal _delivery_buffer
        if not _delivery_buffer:
            return
        batch = _delivery_buffer[:]
        _delivery_buffer.clear()
        try:
            await pool.executemany(
                "INSERT INTO broadcast_delivery_log (broadcast_id, user_id) "
                "VALUES ($1, $2) ON CONFLICT DO NOTHING",
                [(broadcast_id, uid) for uid in batch],
            )
        except asyncio.CancelledError:
            _note_write_cancelled(
                "broadcast_journal", f"[broadcast={broadcast_id}]",
                f"журнал доставок потерял {len(batch)} получателей — докатка "
                "может написать им второй раз")
            raise
        except Exception as _e:
            # Громко и в метрику: потерянная строка журнала означает, что
            # докатка напишет этим людям второй раз. Тихий warning сюда и
            # приводил — узнать об этом можно было только из жалобы.
            logger.error(
                "Рассылка %d: журнал доставок не записался (%d получателей: "
                "%s) — докатка может написать им второй раз",
                broadcast_id, len(batch), _e,
            )
            _reliability_metric("infragram_journal_write_failures_total",
                                len(batch), where="broadcast")

    # Журнал операции по подписчикам (op_id — операция run_broadcast, которая
    # ведёт эту рассылку). Без него карточка операции видела «обработаны без
    # записи по цели», а причины недоставки жили только в status_note.
    # Сбой записи не останавливает рассылку: это отчёт, а не дверь от дублей
    # (дверь — broadcast_delivery_log).
    _journal_step = 0

    async def _journal(uid: int, delivered: bool, category: str = "") -> None:
        nonlocal _journal_step
        if not op_id:
            return
        _journal_step += 1
        try:
            await pool.execute(
                "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                "VALUES($1,$2,$3,$4,$5,$6)",
                *journal_row(int(op_id), _journal_step, uid, delivered, category))
        except asyncio.CancelledError:
            raise
        except Exception as _je:
            logger.warning("Broadcast %d: строка журнала операции %s не записалась: %s",
                           broadcast_id, op_id, _je)

    # Причины недоставки: по ним видно, что «829 ошибок» — это заблокировавшие
    # бота, а не поломка.
    _err_cats: dict[str, int] = {}
    _aborted_reason = ""
    # Кого выводить из аудитории, решает bot_api.recipient_is_gone: ТОЛЬКО
    # заблокировавший бота, удалённый аккаунт и не начинавший диалог.
    #
    # Раньше здесь стоял безусловный mark_user_inactive на любую неудачу без
    # retry_after, то есть is_active=FALSE прилетал и за сетевой сбой, и за 5xx
    # Telegram, и за нашу же кривую HTML-разметку в тексте. Одна незакрытая
    # скобка в рассылке — 400 на каждого получателя — и вся аудитория бота
    # выходила из строя разом, молча и без возможности понять почему.
    async def _drop_if_gone(uid: int, category: str) -> None:
        _err_cats[category or "other"] = _err_cats.get(category or "other", 0) + 1
        await _journal(uid, False, category)
        if bot_api.recipient_is_gone(category):
            # Сбой этой записи не повод бросать рассылку: раньше исключение
            # отсюда выходило из цикла, и ВСЕ оставшиеся получатели не
            # получали ничего, а рассылка закрывалась 'partial' — без докатки.
            # Непомеченный ушедший стоит одной лишней попытки в следующий раз.
            try:
                await db.mark_user_inactive(pool, bot_id, uid, reason=category)
            except asyncio.CancelledError:
                raise
            except Exception as _mi:
                logger.warning(
                    "Broadcast %d: подписчик %s не выведен из аудитории (%s) — "
                    "рассылка идёт дальше", broadcast_id, uid, _mi)

    # Сбой ОДНОЙ отправки — недоставка ОДНОМУ получателю, а не конец рассылки.
    # Исключение из `_deliver` (неожиданный ответ шлюза, ошибка разбора)
    # раньше обрывало цикл: остаток аудитории молча не получал ничего. Теперь
    # такой получатель считается недоставленным с причиной, а цикл идёт
    # дальше. Если же падает КАЖДАЯ отправка подряд — сломано не у
    # получателя, а у нас, и добивать тысячи вызовов той же ошибкой незачем:
    # после `_MAX_CONSECUTIVE_SEND_ERRORS` исключение уходит наверх, как раньше.
    _consecutive_send_errors = 0

    async def _deliver_safe(uid: int, user_text: str) -> tuple[bool, int | None, str]:
        nonlocal _consecutive_send_errors
        try:
            res = await _deliver(uid, user_text)
        except asyncio.CancelledError:
            raise
        except Exception as _de:
            _consecutive_send_errors += 1
            _reliability_metric("infragram_broadcast_send_exceptions_total")
            logger.warning(
                "Broadcast %d: отправка получателю %s упала (%s: %s)",
                broadcast_id, uid, type(_de).__name__, str(_de)[:200])
            if _consecutive_send_errors >= _MAX_CONSECUTIVE_SEND_ERRORS:
                raise
            return False, None, "other"
        _consecutive_send_errors = 0
        return res

    # ОСТАНОВКА СПРАШИВАЕТСЯ У БАЗЫ, А НЕ У ПАМЯТИ ПРОЦЕССА.
    # Отменить рассылку можно было только `cancel()` — снятием asyncio-задачи
    # ЭТОГО процесса. Но запускается рассылка и из Mini App (web), и из
    # операции (воркер), а останавливается через `op_worker._stop_broadcasts`,
    # то есть из воркера: для рассылки, живущей в другом процессе, `cancel()`
    # не находит задачу, пишется только строка 'cancelled' в БД — и цикл,
    # который эту строку никогда не читал, спокойно досылал сообщения ЖИВЫМ
    # ЛЮДЯМ до конца аудитории. Худший класс в этом продукте: владелец нажал
    # «стоп», увидел «остановлено», а рассылка идёт.
    # Решение отдаём общей двери `op_status.stop_requested`: пропавшая строка
    # (рассылку удалили) — тоже стоп. Блип БД стопом НЕ считаем: рвать живую
    # рассылку из-за сетевого сбоя опаснее, чем заметить отмену на следующей
    # проверке.
    # Пропавшая строка считается стопом только ПОСЛЕ того, как мы её хотя бы
    # раз видели: иначе рассылка, запущенная без строки в `broadcasts` (ничто
    # в `run` её наличия не требует — проверка владельца смотрит в
    # `managed_bots`), молча не отправила бы ничего. Исчезла после того, как
    # была, — это удаление владельцем, то есть стоп.
    _stop_checked_at = 0.0
    _stop_seen = False
    _row_seen = False

    async def _owner_stopped() -> bool:
        nonlocal _stop_checked_at, _stop_seen, _row_seen
        _now = time.monotonic()
        if _stop_seen or _now - _stop_checked_at < _STOP_CHECK_TTL_S:
            return _stop_seen
        _stop_checked_at = _now
        try:
            _row = await pool.fetchrow(
                "SELECT status FROM broadcasts WHERE id=$1", broadcast_id)
            if schedule_creator_id is not None and await _scheduled_state() != "ready":
                _stop_seen = True
                return True
        except Exception as _e:
            if schedule_creator_id is not None:
                _stop_seen = True
                logger.warning("Broadcast %d: остановка, проверка допуска расписания недоступна",
                               broadcast_id)
                return True
            logger.warning(
                "Broadcast %d: проверка остановки не прошла (%s) — идём дальше "
                "по прошлому ответу", broadcast_id, _e)
            return _stop_seen
        if _row is None and not _row_seen:
            return False
        _row_seen = _row_seen or _row is not None
        _stop_seen = op_status.stop_requested(_row)
        return _stop_seen

    # _loop_exc captures any exception (including CancelledError) so we can
    # always mark the broadcast final status in DB before propagating.
    _loop_exc: BaseException | None = None
    _stopped_by_owner = False
    try:
        for uid in user_ids:
            if await _owner_stopped():
                _stopped_by_owner = True
                _aborted_reason = ("остановлена владельцем или отозван допуск расписания"
                                   if schedule_creator_id is not None else "остановлена владельцем")
                logger.info(
                    "Broadcast %d: остановлена владельцем после %d отправленных",
                    broadcast_id, sent)
                break
            # Resume support: skip users already reached in a previous run
            if uid in _reached:
                continue

            # Render per-user placeholders
            user_text = text
            if has_placeholders:
                ui = user_map.get(uid, {})
                user_text = _render_for_user(text, ui, bot_name)

            success, retry_after, cat = await _deliver_safe(uid, user_text)
            if success:
                sent += 1
                _reached.add(uid)
                _since_last_flush += 1
                _delivery_buffer.append(uid)
                await _journal(uid, True)
                # Периодический батч-сброс доставок + прогресса в БД
                if len(_delivery_buffer) >= _DELIVERY_FLUSH_INTERVAL:
                    await _flush_delivery_buffer()
                if _since_last_flush >= _PROGRESS_FLUSH_INTERVAL:
                    _since_last_flush = 0
                    try:
                        await _update_progress(sent, failed, "running")
                    except Exception as _fe:
                        logger.debug(
                            "Broadcast %d: progress flush failed (non-fatal): %s",
                            broadcast_id, _fe,
                        )
            else:
                failed += 1
                # Ждём столько, сколько просит Telegram, но не дольше предела:
                # без него ОДИН получатель с длинным retry_after останавливал
                # рассылку целиком на всё это время (services/flood_sleep.py).
                # Пропущенного получателя НЕ помечаем неактивным: он не «мёртв»,
                # он под лимитом, и пометка выкинула бы живого подписчика из
                # аудитории навсегда. Он остаётся в failed этого круга.
                if retry_after and not await flood_sleep.wait_for_retry_after(
                    retry_after, where=f"broadcast#{broadcast_id}"
                ):
                    # В разбивку причин тоже: иначе «не доставлено 40» без
                    # единой причины в пояснении владельцу.
                    _err_cats["flood"] = _err_cats.get("flood", 0) + 1
                    await _journal(uid, False, "flood")
                    logger.info(
                        "Broadcast %d: получатель %s пропущен — лимит дольше предела",
                        broadcast_id, uid,
                    )
                elif retry_after:
                    logger.info(
                        "Broadcast %d: rate-limited, slept %ds",
                        broadcast_id, retry_after,
                    )
                    if schedule_creator_id is not None and await _owner_stopped():
                        _stopped_by_owner = True
                        _aborted_reason = "остановлена владельцем или отозван допуск расписания"
                        break
                    ok, _, cat = await _deliver_safe(uid, user_text)
                    if ok:
                        sent += 1
                        _reached.add(uid)
                        failed -= 1
                        _since_last_flush += 1
                        _delivery_buffer.append(uid)
                        await _journal(uid, True)
                        if len(_delivery_buffer) >= _DELIVERY_FLUSH_INTERVAL:
                            await _flush_delivery_buffer()
                    else:
                        await _drop_if_gone(uid, cat)
                else:
                    await _drop_if_gone(uid, cat)

                # Токен отозван — дальше вся аудитория получит ровно ту же
                # ошибку. Раньше рассылка честно добивала все 10 000 вызовов и
                # заканчивалась «0 отправлено / 10 000 ошибок» без причины.
                if cat == "unauthorized":
                    logger.error(
                        "Broadcast %d: токен бота отозван (401) — останавливаем "
                        "рассылку после %d отправленных",
                        broadcast_id, sent,
                    )
                    _aborted_reason = "токен бота отозван"
                    break

            # Respect per-chat type rate limits.
            # Groups/channels: 20 msg/min max → 3s between sends to same chat.
            # Private users: global 30 msg/s limit → BROADCAST_DELAY (default 0.05s).
            delay = _GROUP_DELAY if uid < 0 else BROADCAST_DELAY
            await asyncio.sleep(delay)
    except BaseException as _exc:
        _loop_exc = _exc
        if not isinstance(_exc, asyncio.CancelledError):
            logger.error(
                "Broadcast %d: send loop aborted after %d sent: %s",
                broadcast_id,
                sent,
                _exc,
                exc_info=True,
            )

    # Финальный сброс оставшихся доставок из буфера
    await _flush_delivery_buffer()

    total = user_count
    if _stopped_by_owner:
        # Честный исход: не «частично доставлено по ошибке», а остановлено.
        # Эту же строку читает подъём прерванных рассылок после рестарта —
        # 'cancelled' в его набор не входит, то есть воскрешения не будет.
        final_status = "cancelled"
    elif _loop_exc is not None:
        final_status = "partial" if sent > 0 else "failed"
    elif total == 0 or len(_reached) >= len(_audience):
        # «Готово» — только когда КАЖДЫЙ получатель этой аудитории есть в
        # журнале доставок, а не когда сошлись два счётчика разной природы.
        final_status = "done"
    elif sent == 0:
        final_status = "failed"
    else:
        final_status = "partial"

    try:
        if await _update_progress(sent, failed, final_status):
            await _set_note(pool, broadcast_id,
                            status_note(final_status, failed, _err_cats, _aborted_reason))
    except Exception as _e:
        logger.warning(
            "Broadcast %d: failed to mark %s: %s", broadcast_id, final_status, _e
        )
    finally:
        _running.pop(broadcast_id, None)
        if _own_session:
            await session.close()

    if _loop_exc is not None:
        raise _loop_exc
    # Разбивка причин: без неё «0 отправлено / 10 000 ошибок» неотличимо от
    # заблокировавшей бота аудитории, хотя это может быть отозванный токен или
    # наша же разметка в тексте.
    _reasons = ", ".join(f"{k}={v}" for k, v in sorted(_err_cats.items())) or "нет"
    logger.info(
        "Broadcast %d %s: sent=%d failed=%d total=%d; причины: %s%s",
        broadcast_id,
        final_status,
        sent,
        failed,
        total,
        _reasons,
        f"; прервано: {_aborted_reason}" if _aborted_reason else "",
    )


def _on_broadcast_done(broadcast_id: int, task: asyncio.Task) -> None:
    """Log unhandled exceptions from broadcast tasks so they aren't silently swallowed."""
    # Снимаем только СВОЮ запись: иначе завершение старой задачи стирало бы
    # из _running живую задачу той же рассылки, и is_running врал бы «не идёт».
    if _running.get(broadcast_id) is task:
        _running.pop(broadcast_id, None)
    exc = task.exception() if not task.cancelled() else None
    if exc:
        logger.error(
            "Broadcast %d raised unhandled exception: %s",
            broadcast_id,
            exc,
            exc_info=exc,
        )


def start(
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession | None,
    broadcast_id: int,
    token: str,
    bot_id: int,
    text: str,
    photo_file_id: str | None = None,
    user_ids: list[int] | None = None,
    buttons: list[dict] | None = None,
    start_delay: float = 0.0,
    silent: bool = False,
    *,
    schedule_creator_id: int | None = None,
    op_id: int | None = None,
) -> bool:
    """Запустить задачу рассылки. False — эта рассылка уже идёт в процессе.

    После рестарта рассылку поднимают двое: `resume_interrupted` и исполнитель
    её операции в очереди. Вторая задача на ту же рассылку гоняла бы тот же
    список параллельно с первой, и часть подписчиков получала бы сообщение
    дважды (журнал доставки пишется после отправки). Поэтому живую задачу не
    подменяем, а второй запуск ничего не делает.
    """
    if is_running(broadcast_id):
        logger.warning(
            "broadcaster.start: рассылка %s уже идёт — второй запуск пропущен",
            broadcast_id,
        )
        return False
    task = asyncio.create_task(
        run(
            pool,
            session,
            broadcast_id,
            token,
            bot_id,
            text,
            photo_file_id,
            user_ids,
            buttons,
            start_delay,
            silent,
            schedule_creator_id=schedule_creator_id,
            op_id=op_id,
        ),
        name=f"broadcast-{broadcast_id}",
    )
    _running[broadcast_id] = task
    task.add_done_callback(lambda t: _on_broadcast_done(broadcast_id, t))
    return True


async def resume_interrupted(
    pool: asyncpg.Pool, session: aiohttp.ClientSession | None = None
) -> None:
    """Перезапустить рассылки, оборвавшиеся на рестарте процесса.

    После рестарта in-memory _running пуст, а в БД остаются рассылки в статусе
    running/pending, чьи asyncio-задачи умерли. broadcaster.run докатывает их,
    пропуская уже доставленных через delivery log (без дублей). Сегментные
    рассылки используют сохранённый target_user_ids, полные — всю аудиторию.
    """
    try:
        rows = await db.get_interrupted_broadcasts(pool)
    except Exception as exc:
        logger.warning("resume_interrupted: не удалось загрузить рассылки: %s", exc)
        return
    if not rows:
        return
    logger.info("resume_interrupted: перезапуск %d прерванных рассылок", len(rows))
    for i, r in enumerate(rows):
        try:
            start(
                pool,
                session,
                r["id"],
                r["token"],
                r["bot_id"],
                r["message_text"] or "",
                r.get("photo_file_id"),
                r.get("target_user_ids"),  # список (сегмент) или None (полная аудитория)
                r.get("buttons"),  # восстановить инлайн-кнопки после рестарта
                start_delay=i * 2.0,  # разносим старты, чтобы не бить по Telegram разом
                silent=bool(r.get("silent")),
                schedule_creator_id=r["created_by"] if r.get("scheduled_id") is not None else None,
            )
        except Exception as exc:
            logger.warning("resume_interrupted: рассылка %s не перезапущена: %s", r.get("id"), exc)


async def abandon_unstarted(pool: asyncpg.Pool, broadcast_id) -> None:
    """Снять запись рассылки, которую так и не поставили в очередь.

    Немедленная рассылка создаётся в два шага: сперва строка в `broadcasts`
    (она нужна исполнителю и прогрессу), потом постановка операции через шину.
    Второй шаг имеет право ОТКАЗАТЬ: гейт тарифа (`PlanRequiredError`) и
    предохранитель Ban Weather (`ImmunityBlockedError`) — это его работа.
    Владелец при этом получал честный отказ, а строка оставалась в 'pending'.

    Беда в том, что ровно статусы ('pending','running') поднимает старт
    процесса (`resume_interrupted`): рабочая ветка едет в прод на каждом пуше,
    и на ближайшем деплое отказанная рассылка уходила ВСЕЙ аудитории бота — без
    операции, без прогресса и мимо предохранителя, который её запретил. То есть
    шторм банов останавливал рассылку ровно до следующего деплоя.

    Отложенная рассылка этого не знала с самого начала: там строка не
    создаётся заранее, и в коде рядом написано, почему.

    Снимаем только то, что ещё не начинало отправку: условие по статусу и
    нулевому счётчику не даёт задеть живую рассылку, если отказ пришёл из
    другого места. Падать нельзя — вызывающий уже решил вернуть отказ.
    """
    if not broadcast_id:
        return
    try:
        await pool.execute(
            "UPDATE broadcasts SET status='cancelled', finished_at=NOW() "
            "WHERE id=$1 AND status='pending' AND sent_count=0",
            int(broadcast_id),
        )
    except Exception as exc:
        logger.error(
            "abandon_unstarted: запись рассылки %s осталась в 'pending' (%s) — "
            "старт процесса может её отправить", broadcast_id, exc,
        )


async def adopt_submitted_broadcast(pool: asyncpg.Pool, op_id, broadcast_id):
    """Чью рассылку на самом деле везёт операция `op_id`. Возвращает её id.

    Немедленная рассылка заводит строку `broadcasts` ДО постановки. Второй тап
    (или повтор клиента после таймаута) заводит СВОЮ строку, а шина узнаёт в
    нём первый и отдаёт уже стоящую операцию (`dedup_ignore_keys` у
    run_broadcast). Своя строка второго тапа тогда никому не нужна и обязана
    перестать быть 'pending' — иначе старт процесса (`resume_interrupted`)
    отправил бы её всей аудитории мимо операции.
    """
    if not op_id or not broadcast_id:
        return broadcast_id
    try:
        owned = await pool.fetchval(
            "SELECT params->>'broadcast_id' FROM operation_queue WHERE id=$1",
            int(op_id))
    except Exception as exc:
        logger.warning("adopt_submitted_broadcast: операция %s не прочиталась "
                       "(%s)", op_id, exc)
        return broadcast_id
    if owned is None or str(owned) == str(broadcast_id):
        return broadcast_id
    await abandon_unstarted(pool, broadcast_id)
    try:
        return int(owned)
    except (TypeError, ValueError):
        return broadcast_id


def cancel(broadcast_id: int) -> bool:
    task = _running.get(broadcast_id)
    if task and not task.done():
        task.cancel()
        _running.pop(broadcast_id, None)
        return True
    return False


def is_running(broadcast_id: int) -> bool:
    task = _running.get(broadcast_id)
    return task is not None and not task.done()


async def mass_broadcast_with_scheduling(
    pool: asyncpg.Pool,
    owner_id: int,
    bot_id: int,
    text: str,
    schedule: dict,
) -> dict:
    """Создать рассылку с расписанием (отложенная отправка).

    schedule = {"schedule_minutes": int} | {"scheduled_for": "ISO datetime"}.
    Возвращает {"ok": True, "broadcast_id": int, "op_id": int} или ошибку.
    """
    import json as _json

    text = validate_string(text, max_len=4096, required=True) or ""
    if not text:
        # Эти отказы доезжают до экрана владельца как есть
        # (`mini_app_broadcast`: `_err(result.get("error"), 400)`), а
        # владелец читает по-русски.
        return {"ok": False, "error": "Текст сообщения пустой"}

    bot_row = await pool.fetchrow(
        "SELECT bot_id, token, username FROM managed_bots "
        "WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
        bot_id, owner_id,
    )
    if not bot_row:
        return {"ok": False, "error": "Бот не найден"}

    segment = (schedule.get("segment") or "all")
    # Общий список условий, а не своя копия: иначе «Спящие» в расписании и
    # «Спящие» в отправке — две разные аудитории.
    _seg_sql, _seg_args = segment_clause(segment)

    # safe_count: сегментный фильтр по last_seen может ссылаться на колонку,
    # которой ещё нет при миграционном лаге — тогда COUNT падает UndefinedColumn.
    # db.safe_count глотает сбой БД → 0, рассылка не падает целиком.
    total = await db.safe_count(
        pool,
        "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND is_active=true "
        "AND suspect=false AND is_blocked=false" + _seg_sql,
        bot_id, *_seg_args,
    )

    buttons = []
    for b in (schedule.get("buttons") or [])[:10]:
        try:
            bt = validate_string(b.get("text"), max_len=64) or ""
            bu = validate_string(b.get("url"), max_len=2048) or ""
        except Exception:
            continue
        if bt and bu.lower().startswith(("http://", "https://")):
            buttons.append({"text": escape_html(bt), "url": bu})

    schedule_minutes = max(0, min(int(schedule.get("schedule_minutes") or 0), 60 * 24 * 30))
    scheduled_for_iso = schedule.get("scheduled_for")

    bot_label = bot_row.get("username") or bot_id
    label = f"Рассылка боту @{bot_label}: {text[:40]}…" if len(text) > 40 else f"Рассылка: {text[:60]}"

    _op_params: dict = {"bot_id": bot_id, "text": text}
    if buttons:
        _op_params["buttons"] = buttons
    if _seg_sql:
        _op_params["segment"] = segment

    broadcast_id = None
    if schedule_minutes <= 0 and not scheduled_for_iso:
        try:
            row = await pool.fetchrow(
                "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by, buttons) "
                "VALUES($1,$2,$3,'pending',$4,$5::jsonb) RETURNING id",
                bot_id, text, total, owner_id, _json.dumps(buttons) if buttons else None,
            )
            broadcast_id = row["id"]
            _op_params["broadcast_id"] = broadcast_id
            from services import operation_bus
            op_id = await operation_bus.submit(
                pool, owner_id, "run_broadcast", _op_params,
                total_items=total, label=label,
            )
            broadcast_id = await adopt_submitted_broadcast(pool, op_id, broadcast_id)
        except Exception as exc:
            logger.exception("mass_broadcast_with_scheduling insert uid=%d", owner_id)
            # Отказ постановки (тариф, предохранитель) не должен оставлять
            # запись, которую поднимет старт процесса — см. abandon_unstarted.
            await abandon_unstarted(pool, broadcast_id)
            # Текст исключения — английский и про внутренности; владельцу
            # нужна причина на его языке, а разбор лежит в журнале выше.
            return {"ok": False,
                    "error": "Не удалось поставить рассылку в очередь — "
                             "повторите позже"}
    else:
        label = f"⏰ {label}"
        from services import operation_bus
        if scheduled_for_iso:
            op_id = await operation_bus.submit(
                pool, owner_id, "run_broadcast", _op_params,
                total_items=total, label=label, scheduled_for=scheduled_for_iso,
            )
        else:
            from services.operation_bus import quantized_schedule_iso
            _sched_iso = quantized_schedule_iso(schedule_minutes)
            op_id = await operation_bus.submit(
                pool, owner_id, "run_broadcast", _op_params,
                total_items=total, label=label, scheduled_for=_sched_iso,
            )

    return {
        "ok": True,
        "broadcast_id": broadcast_id,
        "op_id": op_id,
        "total_users": total,
        "scheduled_minutes": schedule_minutes,
    }


async def resend_undelivered(pool: asyncpg.Pool, owner_id: int, bc_id: int) -> dict:
    """Повторная рассылка ТОЛЬКО недоставленным получателям исходной рассылки.

    Недоставленные = активные подписчики бота, которых нет в broadcast_delivery_log
    исходной рассылки. Единая реализация для mini-app и бота. Скоупится по
    created_by/added_by (владелец). Возвращает {ok, broadcast_id, op_id, total_users}
    или {ok: False, error, code}.
    """
    async def _sfrow(q, *a):
        try:
            r = await pool.fetchrow(q, *a)
            return dict(r) if r else None
        except Exception as e:
            logger.warning("resend_undelivered fetchrow: %s", e)
            return None

    src = await _sfrow(
        "SELECT id, bot_id, message_text, created_by, status_note, "
        "       COALESCE(delivery_log_pruned, FALSE) AS delivery_log_pruned "
        "  FROM broadcasts WHERE id=$1",
        bc_id,
    )
    if not src or int(src.get("created_by") or 0) != owner_id:
        return {"ok": False, "error": "Рассылка не найдена", "code": 404}
    if op_status.needs_restore_review(src.get("status_note")):
        return {"ok": False, "error": op_status.RESTORE_REVIEW_MESSAGE, "code": 409}
    # Журнал доставки этой рассылки вычищен уборкой (старше срока хранения).
    # Недоставленные считаются как «кого нет в журнале», поэтому без журнала
    # повторная отправка ушла бы ВСЕМ подписчикам заново — то есть живым людям
    # пришёл бы спам. Отказываем явно, а не отправляем лишнего.
    if src.get("delivery_log_pruned"):
        return {
            "ok": False,
            "error": (
                "Журнал доставки этой рассылки уже удалён по сроку хранения, "
                "поэтому отправить недоставленным нельзя: сообщение ушло бы "
                "всем подписчикам заново. Создайте новую рассылку."
            ),
            "code": 409,
        }
    bot_id_int = int(src["bot_id"])
    bot_row = await _sfrow(
        "SELECT bot_id FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
        bot_id_int, owner_id,
    )
    if not bot_row:
        return {"ok": False, "error": "Бот не найден", "code": 404}
    text = (src.get("message_text") or "").strip()
    if not text:
        return {"ok": False, "error": "У исходной рассылки нет текста", "code": 400}
    # Рассылка виджета повторяется виджетом (schema_v302). Читается строго:
    # без признака повтор ушёл бы недоставленным подписью «🧩 Виджет: …»
    # обычным текстом.
    try:
        widget_id = await pool.fetchval(
            "SELECT widget_id FROM broadcasts WHERE id=$1", bc_id)
    except asyncpg.UndefinedColumnError:
        widget_id = None
    except Exception as e:
        logger.warning("resend_undelivered widget_id bc=%s: %s", bc_id, e)
        return {"ok": False, "error": "Не удалось прочитать рассылку — повторите позже",
                "code": 503}
    try:
        rows = await pool.fetch(
            """SELECT bu.user_id FROM bot_users bu
               WHERE bu.bot_id=$1 AND bu.is_active=true AND bu.suspect=false
                 AND bu.is_blocked=false
                 AND NOT EXISTS (
                     SELECT 1 FROM broadcast_delivery_log dl
                     WHERE dl.broadcast_id=$2 AND dl.user_id=bu.user_id)""",
            bot_id_int, bc_id,
        )
    except Exception as e:
        logger.warning("resend_undelivered fetch undelivered: %s", e)
        rows = []
    undelivered = [int(r["user_id"]) for r in (rows or [])]
    if not undelivered:
        return {"ok": False,
                "error": "Все активные подписчики уже получили рассылку", "code": 400}
    total = len(undelivered)
    import json as _json
    new_bc = None
    try:
        if widget_id:
            row = await pool.fetchrow(
                "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by, "
                "widget_id) VALUES($1,$2,$3,'pending',$4,$5) RETURNING id",
                bot_id_int, text, total, owner_id, widget_id)
        else:
            row = await pool.fetchrow(
                "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by) "
                "VALUES($1,$2,$3,'pending',$4) RETURNING id",
                bot_id_int, text, total, owner_id)
        new_bc = row["id"]
        label = (f"Повтор недоставленным: {text[:40]}…"
                 if len(text) > 40 else f"Повтор: {text[:60]}")
        from services import operation_bus
        op_id = await operation_bus.submit(
            pool, owner_id, "run_broadcast",
            {"bot_id": bot_id_int, "broadcast_id": new_bc,
             "text": text, "user_ids": undelivered},
            total_items=total, label=label)
        new_bc = await adopt_submitted_broadcast(pool, op_id, new_bc)
        return {"ok": True, "broadcast_id": new_bc, "op_id": op_id, "total_users": total}
    except Exception:
        logger.exception("resend_undelivered bc=%d uid=%d", bc_id, owner_id)
        # Отказ постановки (тариф, предохранитель) не должен оставлять запись,
        # которую поднимет старт процесса — см. abandon_unstarted. Для повтора
        # это дороже всего: у его записи нет target_user_ids, поэтому
        # воскрешённая отправка ушла бы ВСЕЙ аудитории, а не недоставленным.
        await abandon_unstarted(pool, new_bc)
        return {"ok": False, "error": "Не удалось создать повторную рассылку", "code": 500}


# Сегменты аудитории бота — ОДИН список условий на продукт.
#
# Имя намеренно не `segment_audience`: так зовётся функция в
# `services/audience_analytics`, и она отдаёт СТАТИСТИКУ сегментов, а не
# идентификаторы получателей. Два одинаковых имени рядом — приглашение
# выбрать не ту функцию по подписи (в этом проекте так уже выбирали).
#
# Это условие стояло только внутри исполнителя рассылки
# (`op_worker._exec_run_broadcast`), поэтому любой второй путь, которому нужна
# та же аудитория (A/B-рассылка), выбирал между «взять всех» и «списать
# условие себе». Второй список условий означал бы, что «Спящим» в двух местах
# продукта — это две разные аудитории.
BROADCAST_SEGMENTS = {
    "active_7d": " AND last_seen >= now() - interval '7 days'",
    "active_30d": " AND last_seen >= now() - interval '30 days'",
    # Спящие: порог 14 дней — тот же, по которому audience_dna считает churn_risk_pct.
    "inactive_14d": " AND (last_seen IS NULL OR last_seen < now() - interval '14 days')",
}


# Сегмент по ТЕГУ подписчика. Теги у бота есть давно (их пишет автоматизация,
# по ним работает срез списка и выгрузка), а рассылке они были недоступны: ни
# одна аудитория продукта не умела «только те, у кого стоит #опт». Тег — это
# текст владельца, поэтому он идёт ПАРАМЕТРОМ, а не склейкой в запрос, и
# условие собирает одна дверь на счётчик, предпросмотр и отправку.
SEGMENT_TAG_PREFIX = "tag:"
SEGMENT_TAG_MAX = 64


def segment_tag(segment) -> str:
    """Тег сегмента «tag:опт» → «опт». Не тег-сегмент → пустая строка."""
    s = str(segment or "")
    if not s.startswith(SEGMENT_TAG_PREFIX):
        return ""
    return s[len(SEGMENT_TAG_PREFIX):].strip().lstrip("#").strip()[:SEGMENT_TAG_MAX]


# Сегмент по ВОРОНКЕ: «funnel:<id>» — активные (не дошедшие до конца)
# подписчики воронки этого бота. В боте была кнопка «Рассылка подписчикам
# цепочки», в мини-аппе такой аудитории не было (паритет 28.12.2026). Номер
# воронки идёт параметром, а воронка сверяется с ботом рассылки: чужая воронка
# даёт пустую аудиторию, а не чужих подписчиков.
SEGMENT_FUNNEL_PREFIX = "funnel:"


def segment_funnel(segment) -> int:
    """Номер воронки сегмента «funnel:12» → 12. Не воронка или мусор → 0."""
    s = str(segment or "")
    if not s.startswith(SEGMENT_FUNNEL_PREFIX):
        return 0
    raw = s[len(SEGMENT_FUNNEL_PREFIX):].strip()
    if not raw.isdigit():
        return 0
    n = int(raw)
    return n if 0 < n <= 2**31 - 1 else 0


def segment_clause(segment, next_ph: int = 2) -> tuple[str, list]:
    """Условие сегмента и его параметры ПОСЛЕ bot_id ($1).

    Запрос обязан брать таблицу `bot_users` под её именем (без псевдонима) —
    условие ссылается на её колонки напрямую.
    """
    raw = str(segment or "")
    if raw.startswith(SEGMENT_FUNNEL_PREFIX):
        fid = segment_funnel(raw)
        if not fid:
            return " AND FALSE", []
        return (" AND EXISTS (SELECT 1 FROM funnel_subscriptions fs"
                "             JOIN funnels f ON f.id=fs.funnel_id"
                "             WHERE f.bot_id=bot_users.bot_id AND fs.user_id=bot_users.user_id"
                f"               AND fs.funnel_id=${next_ph} AND fs.completed=false)",
                [fid])
    tag = segment_tag(segment)
    if raw.startswith(SEGMENT_TAG_PREFIX) and not tag:
        # Сломанный тег-сегмент фейлится ЗАКРЫТО: пустое условие означало бы
        # «вся аудитория», то есть сообщение всем подписчикам вместо среза.
        return " AND FALSE", []
    if tag:
        return (" AND EXISTS (SELECT 1 FROM user_tags ut"
                "             WHERE ut.bot_id=bot_users.bot_id"
                f"               AND ut.user_id=bot_users.user_id AND ut.tag=${next_ph})",
                [tag])
    return BROADCAST_SEGMENTS.get(str(segment or "all"), ""), []


def is_known_segment(segment) -> bool:
    """«all», известное временное окно, непустой тег или воронка."""
    s = str(segment or "all")
    return (s == "all" or s in BROADCAST_SEGMENTS or bool(segment_tag(s))
            or bool(segment_funnel(s)))


def is_subset_segment(segment) -> bool:
    """Сегмент сужает аудиторию (а значит, рассылка идёт по подмножеству)."""
    s = str(segment or "all")
    return bool(BROADCAST_SEGMENTS.get(s)) or bool(segment_tag(s)) or bool(segment_funnel(s))


async def broadcast_audience_ids(pool, bot_id: int, segment: str | None = None) -> list[int]:
    """Активные подписчики бота, суженные сегментом. Пустой/незнакомый — все."""
    cond, args = segment_clause(segment)
    rows = await pool.fetch(
        "SELECT user_id FROM bot_users WHERE bot_id=$1 AND is_active=TRUE "
        "AND is_blocked=FALSE AND suspect=FALSE" + cond, int(bot_id), *args)
    return [int(r["user_id"]) for r in (rows or [])]


async def ab_test_broadcast(
    pool: asyncpg.Pool,
    owner_id: int,
    bot_id: int,
    variants: list[dict],
    *,
    segment: str | None = None,
    buttons: list | None = None,
    silent: bool = False,
    schedule_minutes: int = 0,
) -> dict:
    """A/B тестирование рассылок.

    variants = [{"text": str, "weight": int}, ...]. Каждый вариант — отдельная
    рассылка, аудитория делится пропорционально weight.
    Возвращает {"ok": True, "broadcasts": [{"variant_index": int, "broadcast_id": int, ...}]}.

    Сегмент, кнопки, тихая отправка и отсрочка — те же, что у обычной
    рассылки, и доезжают до того же исполнителя: иначе экран обещал бы
    «Спящим» и «через 3 часа», а A/B уходил бы всем и сразу.

    Отказы — по-русски: они доезжают до экрана владельца как есть.
    """
    import json as _json
    import random as _rand

    if not variants or not isinstance(variants, list):
        return {"ok": False, "error": "Нужны варианты текста списком"}
    if len(variants) > 10:
        return {"ok": False, "error": "Вариантов не больше десяти"}

    bot_row = await pool.fetchrow(
        "SELECT bot_id, token, username FROM managed_bots "
        "WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
        bot_id, owner_id,
    )
    if not bot_row:
        return {"ok": False, "error": "Бот не найден"}

    user_ids = await broadcast_audience_ids(pool, bot_id, segment)
    if not user_ids:
        return {"ok": False, "error": "В этом сегменте нет активных подписчиков"}

    total_weight = sum(max(1, v.get("weight", 1)) for v in variants)
    _rand.shuffle(user_ids)
    chunks: list[list[int]] = []
    offset = 0
    for v in variants:
        w = max(1, v.get("weight", 1))
        size = max(1, int(len(user_ids) * w / total_weight))
        chunks.append(user_ids[offset:offset + size])
        offset += size
    if offset < len(user_ids):
        chunks[-1].extend(user_ids[offset:])

    results = []
    for idx, (v, chunk) in enumerate(zip(variants, chunks)):
        text = (v.get("text") or "").strip()
        if not text or not chunk:
            continue
        text = validate_string(text, max_len=4096) or ""
        if not text:
            continue

        bc_id = None
        try:
            row = await pool.fetchrow(
                "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by) "
                "VALUES($1,$2,$3,'pending',$4) RETURNING id",
                bot_id, text, len(chunk), owner_id,
            )
            bc_id = row["id"]
            _op_params = {"bot_id": bot_id, "text": text, "broadcast_id": bc_id, "user_ids": chunk}
            if buttons:
                _op_params["buttons"] = buttons
            if silent:
                _op_params["silent"] = True
            from services import operation_bus
            # Время запуска считает общий помощник: окно идемпотентности
            # сравнивает scheduled_for ТОЧНО, а «сейчас + N минут» у двух
            # тапов различается микросекундами — дедуп не срабатывал бы ни
            # разу, и два тапа дали бы два A/B по той же аудитории.
            _when = (operation_bus.quantized_schedule_iso(int(schedule_minutes))
                     if int(schedule_minutes or 0) > 0 else None)
            op_id = await operation_bus.submit(
                pool, owner_id, "run_broadcast", _op_params,
                total_items=len(chunk), scheduled_for=_when,
                label=f"A/B вариант {idx + 1}: {text[:30]}",
            )
            bc_id = await adopt_submitted_broadcast(pool, op_id, bc_id)
            results.append({"variant_index": idx, "broadcast_id": bc_id, "op_id": op_id, "users": len(chunk)})
        except Exception as exc:
            logger.warning("ab_test_broadcast variant %d failed: %s", idx, exc)
            # Вариант, который не поставили, обязан перестать быть «ожидающим»:
            # его аудитория — доля от общей, и воскрешённая отправка ушла бы
            # всем сразу (см. abandon_unstarted).
            await abandon_unstarted(pool, bc_id)

    return {"ok": True, "broadcasts": results, "total_users": len(user_ids)}


async def get_broadcast_analytics(
    pool: asyncpg.Pool,
    owner_id: int,
    broadcast_id: int,
) -> dict:
    """Аналитика рассылки: статус, доставка, клики, ошибка.

    Возвращает сводку по рассылке с проверкой владения.
    """
    if broadcast_id <= 0 or owner_id <= 0:
        return {"ok": False, "error": "Неверные параметры запроса"}
    row = await pool.fetchrow(
        """SELECT b.id, b.bot_id, b.message_text, b.status,
                  b.sent_count, b.failed_count, b.total_users, b.created_at,
                  b.buttons, b.silent,
                  mb.username AS bot_username
           FROM broadcasts b
           JOIN managed_bots mb ON mb.bot_id = b.bot_id
           WHERE b.id = $1 AND b.created_by = $2""",
        broadcast_id, owner_id,
    )
    if not row:
        return {"ok": False, "error": "Рассылка не найдена"}

    delivery_log = await pool.fetch(
        # В broadcast_delivery_log колонка называется delivered_at; sent_at нет,
        # и журнал доставки в отчёте падал вместе со всем отчётом.
        "SELECT user_id, delivered_at AS sent_at FROM broadcast_delivery_log "
        "WHERE broadcast_id = $1 ORDER BY delivered_at LIMIT 1000",
        broadcast_id,
    )

    sent = int(row.get("sent_count") or 0)
    failed = int(row.get("failed_count") or 0)
    total = int(row.get("total_users") or 0)
    delivery_rate = round(sent / total * 100, 1) if total > 0 else 0

    hourly: dict[str, int] = {}
    for d in delivery_log:
        ts = d.get("sent_at")
        if ts:
            key = ts.strftime("%H:00") if hasattr(ts, "strftime") else str(ts)[:13]
            hourly[key] = hourly.get(key, 0) + 1

    return {
        "ok": True,
        "broadcast_id": broadcast_id,
        "bot_id": row["bot_id"],
        "bot_username": row.get("bot_username"),
        "message_text": row.get("message_text"),
        "status": row.get("status"),
        "sent_count": sent,
        "failed_count": failed,
        "total_users": total,
        "delivery_rate_pct": delivery_rate,
        "has_buttons": bool(row.get("buttons")),
        "silent": bool(row.get("silent")),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "delivery_hourly": hourly,
    }
