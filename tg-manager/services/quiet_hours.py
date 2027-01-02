"""Тихие часы уведомлений и сводка за них.

Уведомления бота шли круглосуточно: итог ночной операции, новый подписчик,
сдвиг позиции будили владельца в три часа ночи. Выключить можно было только
тип целиком — и тогда терялись и дневные. У лидеров (Slack, amoCRM, ManyChat)
есть «не беспокоить» со сводкой после.

Как устроено:

* окно тишины — часы ``quiet_start``..``quiet_end`` в часовом поясе владельца
  (``notification_settings``; пояс мини-апп присылает из браузера, без него —
  Москва). Окно может переходить через полночь (23–8);
* в окне ``notify_if_enabled`` не отправляет несрочное, а кладёт текст в
  ``notification_held`` (см. :func:`should_hold`, :func:`hold`);
* срочное — ограничения и флуд аккаунтов — идёт сразу: это то, что нужно
  чинить, пока аккаунт не ушёл в бан (:data:`URGENT`);
* цикл :func:`run` раз в несколько минут отправляет каждому, у кого окно
  закончилось, ОДНО сообщение-сводку и чистит очередь.

Отказ модуля не глушит уведомление: при любой ошибке чтения настроек
уведомление уходит как раньше. Потерять ночью отчёт хуже, чем разбудить.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import html
import logging
import re
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

log = logging.getLogger(__name__)

# Уровни уведомлений. «Нужно действие» идёт сразу, и ночью тоже: ограничение
# аккаунта или флуд, оставленные до утра, — это аккаунт, потерянный к утру, а
# клиент, ждущий ответа до утра, — потерянная продажа. «Инфо» в тихие часы
# (и всегда, если владелец выбрал «только сводкой») копится в сводку.
# Третий уровень — «тишина» — это выключенный тумблер типа.
ACTION = "action"
INFO = "info"
LEVELS = {
    "restriction": ACTION,     # ограничения, защита аккаунтов, волна банов
    "flood_warning": ACTION,
    "leads": ACTION,           # горячий лид из сценария или по намерению
    "op_complete": INFO,
    "new_user": INFO,
    "position_change": INFO,
    "reports": INFO,           # ежедневные отчёты фоновых сервисов
    "advice": INFO,            # советы «организма», зависшие подключения
    "deploy": INFO,
}
URGENT = frozenset(p for p, lvl in LEVELS.items() if lvl == ACTION)


def level_of(pref: str) -> str:
    """Уровень типа; неизвестный тип — «инфо» (будить ради него нельзя)."""
    return LEVELS.get(pref, INFO)

DEFAULT_TZ = "Europe/Moscow"
FLUSH_EVERY = 300          # секунд между обходами очереди
DIGEST_MAX_ITEMS = 15      # строк в сводке, дальше — «и ещё N»
DIGEST_LINE_MAX = 160      # символов на строку сводки
HELD_PER_USER_MAX = 500    # потолок очереди на владельца за одну ночь

PREF_LABELS = {
    "op_complete": "🧾 Операции",
    "new_user": "👤 Новые подписчики",
    "position_change": "📈 Позиции в поиске",
    "deploy": "🚀 Обновления",
    "reports": "📋 Отчёты",
    "advice": "💡 Советы",
}

PRESETS = ((22, 8), (23, 8), (0, 9))


def tz_or_default(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo((name or "").strip() or DEFAULT_TZ)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TZ)


def valid_tz(name: Optional[str]) -> Optional[str]:
    """Имя пояса, если такой есть, иначе None (чужое значение не пишем)."""
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > 64:
        return None
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return name


def in_quiet(now_utc: dt.datetime, start: int, end: int, tz: Optional[str]) -> bool:
    """Попадает ли момент в окно тишины [start, end) по местным часам.

    start == end — окна нет (иначе «тихо всегда» выглядело бы как настройка).
    """
    start, end = int(start) % 24, int(end) % 24
    if start == end:
        return False
    h = now_utc.astimezone(tz_or_default(tz)).hour
    if start < end:
        return start <= h < end
    return h >= start or h < end


def window_label(start: int, end: int) -> str:
    return f"{int(start):02d}:00–{int(end):02d}:00"


async def save(pool, uid: int, enabled: bool, start: int, end: int,
               tz: Optional[str] = None) -> None:
    """Записать тихие часы. Неизвестный пояс не пишется: остаётся прежний."""
    if not (0 <= int(start) <= 23 and 0 <= int(end) <= 23):
        raise ValueError("quiet hours must be 0..23")
    await pool.execute(
        "INSERT INTO notification_settings(user_id, quiet_enabled, quiet_start, "
        "quiet_end, tz, tz_auto) VALUES($1,$2,$3,$4,COALESCE($5,'Europe/Moscow'),$5 IS NULL) "
        "ON CONFLICT(user_id) DO UPDATE SET quiet_enabled=$2, quiet_start=$3, "
        "quiet_end=$4, tz=COALESCE($5, notification_settings.tz), "
        # Пояс из Настроек — выбор человека: пояс устройства его больше не
        # перезапишет (note_device_zone ниже).
        "tz_auto=CASE WHEN $5 IS NULL THEN notification_settings.tz_auto ELSE FALSE END, "
        "updated_at=now()",
        uid, bool(enabled), int(start), int(end), valid_tz(tz))


async def note_device_zone(pool, uid: int, name: Optional[str]) -> bool:
    """Пояс устройства из мини-аппа — пояс владельца, пока он не выбрал свой.

    Без этого пояс оставался московским у всех, кто не нажимал «Сохранить» в
    Настройках: тихие часы, сводки и время в боте шли на час-три мимо. Выбор
    в Настройках (save выше) снимает tz_auto, и устройство его не трогает.
    → True, если пояс записан.
    """
    tz = valid_tz(name)
    if not tz:
        return False
    row = await pool.fetchrow(
        "INSERT INTO notification_settings(user_id, tz) VALUES($1, $2) "
        "ON CONFLICT(user_id) DO UPDATE SET tz=EXCLUDED.tz, updated_at=now() "
        "WHERE notification_settings.tz_auto AND notification_settings.tz <> EXCLUDED.tz "
        "RETURNING tz", int(uid), tz)
    return row is not None


async def _settings(pool, uid: int):
    # SELECT *: digest_only появился в v312, без миграции читаем как «выкл».
    return await pool.fetchrow(
        "SELECT * FROM notification_settings WHERE user_id=$1", uid)


def _get(row, key, default=None):
    try:
        return row[key] if key in row.keys() else default
    except (AttributeError, KeyError):
        try:
            return row.get(key, default)
        except AttributeError:
            return default


async def save_digest(pool, uid: int, digest_only: bool, hour: int = 9) -> None:
    """«Несрочное — только сводкой» и час этой сводки по местному времени."""
    if not 0 <= int(hour) <= 23:
        raise ValueError("digest hour must be 0..23")
    await pool.execute(
        "INSERT INTO notification_settings(user_id, digest_only, digest_hour) "
        "VALUES($1,$2,$3) ON CONFLICT(user_id) DO UPDATE SET digest_only=$2, "
        "digest_hour=$3, updated_at=now()", uid, bool(digest_only), int(hour))


async def should_hold(pool, uid: int, pref: str,
                      now_utc: Optional[dt.datetime] = None) -> bool:
    """Придержать ли уведомление: до конца тихих часов или до ежедневной сводки."""
    if level_of(pref) == ACTION:
        return False
    try:
        row = await _settings(pool, uid)
        if not row:
            return False
        # Строго True: «что-то истинное» от чужого пула или старой схемы не
        # должно глушить уведомления.
        if _get(row, "digest_only") is True:
            return True
        if row["quiet_enabled"] is not True:
            return False
        now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
        return in_quiet(now_utc, int(row["quiet_start"]), int(row["quiet_end"]), row["tz"])
    except Exception:
        # Колонок нет (миграция v291 не накатилась) или база моргнула —
        # уведомление уходит как раньше.
        log.debug("quiet_hours: settings read failed uid=%s", uid, exc_info=True)
        return False


async def hold(pool, uid: int, pref: str, text: str) -> bool:
    """Положить уведомление в очередь сводки. False — не получилось (тогда
    вызывающий отправляет как обычно)."""
    try:
        n = await pool.fetchval(
            "SELECT COUNT(*) FROM notification_held WHERE user_id=$1", uid)
        if (n or 0) >= HELD_PER_USER_MAX:
            # Очередь полна: сводка и так будет «и ещё много». Новое не
            # копим и не будим — это несрочное.
            log.info("quiet_hours: queue full uid=%s, %s dropped", uid, pref)
            return True
        await pool.execute(
            "INSERT INTO notification_held(user_id, pref, text) VALUES ($1, $2, $3)",
            uid, pref, text)
        return True
    except Exception:
        log.warning("quiet_hours: hold failed uid=%s pref=%s", uid, pref, exc_info=True)
        return False


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def plain_line(text: str) -> str:
    """Уведомление (HTML Telegram) — в одну строку сводки, без разметки."""
    s = html.unescape(_TAG.sub(" ", text or ""))
    s = _WS.sub(" ", s).strip()
    if len(s) > DIGEST_LINE_MAX:
        s = s[:DIGEST_LINE_MAX - 1].rstrip() + "…"
    return s


def build_digest(rows: list, window: str, *, daily: bool = False) -> str:
    """Сводка: по типам, свежие сверху, с честным счётом скрытого."""
    total = len(rows)
    by_pref: dict[str, list] = {}
    for r in rows:
        by_pref.setdefault(r["pref"], []).append(r)
    head = (f"🗞 <b>Сводка за день</b> — уведомлений: {total}" if daily
            else f"🌙 <b>Пока были тихие часы ({window})</b> — уведомлений: {total}")
    lines = [head]
    shown = 0
    for pref, items in by_pref.items():
        label = PREF_LABELS.get(pref, "🔔 Прочее")
        lines.append(f"\n<b>{label}</b> · {len(items)}")
        for r in items[-5:]:
            if shown >= DIGEST_MAX_ITEMS:
                break
            t = r["created_at"]
            hhmm = t.strftime("%H:%M") if hasattr(t, "strftime") else ""
            lines.append(f"• {hhmm} {html.escape(plain_line(r['text']))}".rstrip())
            shown += 1
        if len(items) > 5:
            lines.append(f"  <i>…и ещё {len(items) - 5}</i>")
    if total > shown:
        lines.append(f"\n<i>Показано {shown} из {total}. Подробности — в разделах мини-аппа.</i>")
    return "\n".join(lines)


async def _delivery_batch(pool, uid: int, tz: Optional[str]):
    """Прочитать текущее разрешение вместе с очередью одного владельца.

    Отсутствующие настройки/старые схемы и типы без тумблера по-прежнему
    разрешены. Содержимое выключенных типов не возвращается из БД; их ID всё
    равно входят в границу обработанной пачки.
    """
    from database.db import NOTIFY_PREFS

    examined = await pool.fetch(
        """SELECT h.id, h.pref,
                  CASE WHEN h.pref = ANY($3::text[])
                        AND to_jsonb(s) -> h.pref = 'false'::jsonb
                       THEN NULL ELSE h.text END AS text,
                  h.created_at AT TIME ZONE $2 AS created_at
             FROM notification_held h
             LEFT JOIN notification_settings s ON s.user_id = h.user_id
            WHERE h.user_id = $1 ORDER BY h.id""",
        uid, str(tz_or_default(tz)), NOTIFY_PREFS)
    return [r for r in examined if r["text"] is not None], [r["id"] for r in examined]


async def _consume_suppressed_batch(pool, uid: int, examined_ids: list[int]) -> None:
    # Только видимые снимку записи: параллельная транзакция может получить
    # меньший ID, но закоммитить его позднее.
    await pool.execute(
        "DELETE FROM notification_held WHERE user_id=$1 AND id = ANY($2::bigint[])",
        uid, examined_ids)


async def _consume_batch(pool, uid: int, max_id: int) -> None:
    # Это только копия для доставки, не история в ленте мини-аппа.
    # Выключенные строки не должны пережить обработанную пачку и всплыть
    # после включения тумблера или заполнять очередь владельца.
    await pool.execute(
        "DELETE FROM notification_held WHERE user_id=$1 AND id <= $2", uid, max_id)


async def flush_once(pool, bot, now_utc: Optional[dt.datetime] = None) -> int:
    """Отправить сводки тем, у кого окно тишины закончилось. Возвращает число
    отправленных сводок."""
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    owners = await pool.fetch(
        "SELECT DISTINCT ON (h.user_id) h.user_id AS held_uid, s.* "
        "FROM notification_held h "
        "LEFT JOIN notification_settings s ON s.user_id = h.user_id "
        "ORDER BY h.user_id")
    sent = 0
    for o in owners:
        uid = _get(o, "held_uid") or o["user_id"]
        if o["quiet_enabled"] and in_quiet(now_utc, o["quiet_start"], o["quiet_end"], o["tz"]):
            continue  # ещё ночь у этого владельца
        daily = _get(o, "digest_only") is True
        if daily and not digest_due(now_utc, _get(o, "digest_hour", 9),
                                    _get(o, "last_digest_at"), o["tz"]):
            continue  # сводка за день — в свой час, раз в сутки
        if daily and await _morning_report_carries(pool, uid, now_utc):
            continue  # её принесёт утренний отчёт одним сообщением
        rows, examined_ids = await _delivery_batch(pool, uid, o["tz"])
        if not examined_ids:
            continue
        if not rows:
            await _consume_suppressed_batch(pool, uid, examined_ids)
            continue  # не отправляли и не отмечаем дневную сводку
        window = window_label(o["quiet_start"] if o["quiet_start"] is not None else 23,
                              o["quiet_end"] if o["quiet_end"] is not None else 8)
        try:
            await _send_digest(pool, bot, uid, rows, window, daily=daily)
        except Exception as exc:
            from database.db import _notify_failure_is_permanent
            if not _notify_failure_is_permanent(exc):
                log.warning("quiet_hours: digest not sent uid=%s: %s", uid, str(exc)[:120])
                continue  # повторим на следующем обходе
            log.info("quiet_hours: digest dropped uid=%s (permanent): %s", uid, str(exc)[:120])
        await _consume_batch(pool, uid, examined_ids[-1])
        if daily:
            await pool.execute(
                "UPDATE notification_settings SET last_digest_at=$2 WHERE user_id=$1",
                uid, now_utc)
        sent += 1
    return sent


def split_by_topic(rows: list, chosen=None) -> list[tuple[str, list]]:
    """Сводку — по темам уведомлений: (вид, строки) в порядке тем. ЧИСТАЯ.

    Вид, который владелец оставил в общей ленте (`chosen` без него), остаётся
    одной общей частью с ключом "" — она уходит в личку, как раньше."""
    from services import notify_topics as T
    parts: dict[str, list] = {}
    for r in rows:
        cat = T.category_for(r["pref"])
        if chosen is not None and cat not in chosen:
            cat = ""
        parts.setdefault(cat, []).append(r)
    order = [""] + list(T.CATEGORIES)
    return [(k, parts[k]) for k in order if k in parts]


async def _send_digest(pool, bot, uid: int, rows: list, window: str, *, daily: bool) -> None:
    """Темы выключены — одна сводка, как раньше. Включены — своя сводка в каждую тему:
    ночные лиды ждут в «Торговле», ночные сбои — в «Сбоях».

    Сбой на одной из частей поднимается: пачка не отмечается, следующий обход
    повторит всю сводку (уже доставленные части придут второй раз — дешевле,
    чем потерять ночные уведомления)."""
    from services import notify_topics as T
    settings = await T.load_settings(pool, uid)
    if not settings:
        await T.send(pool, bot, uid, "digest", build_digest(rows, window, daily=daily),
                     parse_mode="HTML")
        return
    for cat, part in split_by_topic(rows, settings.get("categories")):
        # Часть "" — виды, оставленные в общей ленте: в личку без темы.
        target = (T.Target(chat_id=int(uid)) if not cat else
                  await T.target_for(pool, bot, uid, "digest", topic=cat, settings=settings))
        await T.send(pool, bot, uid, "digest", build_digest(part, window, daily=daily),
                     parse_mode="HTML", target=target)


async def _morning_report_carries(pool, uid: int, now_utc: dt.datetime) -> bool:
    """Утренний отчёт (services/weekly_report) сегодня ещё впереди и сам
    принесёт несрочное: тогда отдельную сводку не шлём, иначе утром пришли бы
    два сообщения подряд. После окна отчёта сводка уходит сама — на случай,
    если отчёт не дошёл. Сбой чтения — «не принесёт»: сводка уйдёт как обычно."""
    try:
        from services import weekly_report
        # Час окна — по часам ВЛАДЕЛЬЦА: по UTC утро владельца в Алматы уже
        # прошло, и сводка уходила отдельным сообщением за час до отчёта.
        return await weekly_report.morning_report_pending(pool, uid, now_utc)
    except Exception:
        return False


async def take_daily_section(pool, uid: int, now_utc: Optional[dt.datetime] = None):
    """Несрочное, накопленное для сводки за день, — блоком для утреннего
    отчёта. Только если владелец выбрал «несрочное одной сводкой» и час
    сводки уже наступил. Возвращает (html, max_id) или (None, None)."""
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    try:
        o = await _settings(pool, uid)
        if not o or _get(o, "digest_only") is not True:
            return None, None
        if not digest_due(now_utc, _get(o, "digest_hour", 9),
                          _get(o, "last_digest_at"), _get(o, "tz")):
            return None, None
        rows, examined_ids = await _delivery_batch(pool, uid, _get(o, "tz"))
        if examined_ids and not rows:
            await _consume_suppressed_batch(pool, uid, examined_ids)
    except Exception:
        log.debug("quiet_hours: блок сводки не прочитан uid=%s", uid, exc_info=True)
        return None, None
    if not rows:
        return None, None
    body = build_digest(rows, "", daily=True).replace(
        "🗞 <b>Сводка за день</b>", "🔔 <b>Несрочные уведомления</b>", 1)
    return body, examined_ids[-1]


async def mark_daily_sent(pool, uid: int, max_id: int,
                          now_utc: Optional[dt.datetime] = None) -> None:
    """Блок сводки ушёл в составе отчёта: очистить очередь и отметить день."""
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    await _consume_batch(pool, uid, max_id)
    await pool.execute(
        "UPDATE notification_settings SET last_digest_at=$2 WHERE user_id=$1",
        uid, now_utc)


def digest_due(now_utc: dt.datetime, hour, last_at, tz: Optional[str]) -> bool:
    """Пора ли ежедневной сводке: местный час не раньше заданного, и сегодня
    по местному календарю её ещё не было."""
    zone = tz_or_default(tz)
    local = now_utc.astimezone(zone)
    try:
        hour = int(hour if hour is not None else 9)
    except (TypeError, ValueError):
        hour = 9
    if local.hour < hour:
        return False
    if last_at is None:
        return True
    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=dt.timezone.utc)
    return last_at.astimezone(zone).date() < local.date()


async def run(pool, bot) -> None:
    log.info("quiet_hours: starting")
    while True:
        try:
            await flush_once(pool, bot)
        except Exception:
            log.exception("quiet_hours: обход не удался")
        await asyncio.sleep(FLUSH_EVERY)
