"""Часовой пояс подписчика по часам, в которые он сам пишет боту.

ЗАЧЕМ. Пояс получателя Telegram не сообщает. Правило `recipient_time` берёт
его из поля контакта (если сценарий спросил) или угадывает по языку клиента:
`ru` → Москва. Для русскоязычного из Владивостока это промах на семь часов —
«окно отправки 09–21» приходило ему с двух ночи. Своё время человек не
называл, но показывал: он молчит, когда спит.

КАК. На каждое входящее сообщение растёт счётчик его часа (UTC). Когда
сообщений набралось достаточно, ищем самое тихое окно из шести часов подряд:
его середина — это середина сна, а люди спят около трёх ночи. Отсюда смещение
от UTC. Пояс отдаём как `Etc/GMT∓N` — честно ровно то, что знаем: смещение, а
не страну; переход на летнее время по часам сообщений не угадать, и делать
вид, что угадали, нельзя.

ЧЕГО НЕ ДЕЛАЕМ. Пока сообщений мало — не отвечаем ничего (`None`), и правило
пояса работает как раньше. Выдумать смещение по трём сообщениям хуже, чем
признать, что мы его не знаем.
"""
from __future__ import annotations

import datetime as dt
import logging

log = logging.getLogger(__name__)

# Сколько нужно, чтобы ответу можно было верить. Пороги на глаз подобрать
# нельзя: десяток сообщений в один час — это один вечер, а не распорядок.
MIN_MESSAGES = 12
MIN_DISTINCT_HOURS = 4
# Окно сна по местным часам — 00:00–06:00; его середина 2:30, а не 3:00:
# шесть часов считаются от 0 до 5, и центр лежит между третьим и четвёртым.
# На целых трёх ответ съезжал ровно на час.
SLEEP_WINDOW = 6
SLEEP_CENTER = 2.5
# Смещения, которые бывают у людей.
MIN_OFFSET, MAX_OFFSET = -12, 14


async def note(pool, bot_id: int, user_id: int, when=None) -> None:
    """Отметить час входящего сообщения. Сбой не должен ронять ответ боту."""
    try:
        moment = when or dt.datetime.now(dt.timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt.timezone.utc)
        await pool.execute(
            "INSERT INTO bot_user_hours(bot_id, user_id, hour, n) VALUES($1,$2,$3,1) "
            "ON CONFLICT (bot_id, user_id, hour) DO UPDATE "
            "SET n = bot_user_hours.n + 1",
            int(bot_id), int(user_id), int(moment.astimezone(dt.timezone.utc).hour))
    except Exception:
        log.debug("subscriber_hours: час не записан", exc_info=True)


def offset_from_hours(counts: dict[int, int]) -> int | None:
    """Смещение от UTC по гистограмме часов. ЧИСТАЯ. None — данных мало.

    Самое тихое окно из шести часов подряд — это сон. Его середина у людей
    приходится примерно на три ночи, отсюда смещение.
    """
    hist = {h: int(n) for h, n in (counts or {}).items()
            if isinstance(h, int) and 0 <= h <= 23 and int(n) > 0}
    if sum(hist.values()) < MIN_MESSAGES or len(hist) < MIN_DISTINCT_HOURS:
        return None
    full = [hist.get(h, 0) for h in range(24)]
    best_start, best_sum = 0, None
    for start in range(24):
        total = sum(full[(start + i) % 24] for i in range(SLEEP_WINDOW))
        # Строгое сравнение: при равенстве остаётся первое окно, и ответ не
        # зависит от порядка перебора.
        if best_sum is None or total < best_sum:
            best_start, best_sum = start, total
    # Весь суточный круг одинаково шумный — распорядка нет, врать не о чем.
    if best_sum is not None and best_sum * 24 >= sum(full) * SLEEP_WINDOW:
        return None
    center_utc = (best_start + (SLEEP_WINDOW - 1) / 2) % 24
    offset = round(SLEEP_CENTER - center_utc)
    # Приводим к привычному виду: −12…+14 вместо, например, +19.
    while offset > MAX_OFFSET:
        offset -= 24
    while offset < MIN_OFFSET:
        offset += 24
    return int(offset)


def zone_of_offset(offset: int | None) -> str | None:
    """Имя пояса для смещения. ЧИСТАЯ.

    `Etc/GMT` считает наоборот: `Etc/GMT-3` — это UTC+3. Поэтому знак
    переворачиваем здесь, один раз, а не в каждом вызывающем.
    """
    if offset is None:
        return None
    offset = int(offset)
    if not (MIN_OFFSET <= offset <= MAX_OFFSET):
        return None
    if offset == 0:
        return "Etc/GMT"
    return f"Etc/GMT{'-' if offset > 0 else '+'}{abs(offset)}"


async def zone_for(pool, bot_id: int, user_id: int) -> str | None:
    """Пояс подписчика по его сообщениям. None — сообщений ещё мало."""
    try:
        rows = await pool.fetch(
            "SELECT hour, n FROM bot_user_hours WHERE bot_id=$1 AND user_id=$2",
            int(bot_id), int(user_id))
    except Exception:
        log.debug("subscriber_hours: часы не прочитаны", exc_info=True)
        return None
    return zone_of_offset(offset_from_hours({int(r["hour"]): int(r["n"]) for r in rows}))


_COVERAGE_SQL = """
WITH per AS (
  SELECT user_id, sum(n) AS total, count(*) AS hours
    FROM bot_user_hours WHERE bot_id = $1 GROUP BY user_id
)
SELECT count(*) FILTER (WHERE total >= $2 AND hours >= $3) AS known,
       count(*) AS seen
  FROM per
"""


async def coverage(pool, bot_id: int) -> dict:
    """Скольким подписчикам бота мы уже знаем время, скольким — ещё нет.

    Это число показывается владельцу: обещать «пишем по времени человека» и
    молчать о том, что у половины оно неизвестно, — та же неправда.
    """
    try:
        row = await pool.fetchrow(_COVERAGE_SQL, int(bot_id), MIN_MESSAGES,
                                  MIN_DISTINCT_HOURS)
    except Exception:
        log.warning("subscriber_hours: охват не посчитан", exc_info=True)
        return {"known": 0, "seen": 0, "unknown": 0}
    known, seen = int(row["known"] or 0), int(row["seen"] or 0)
    return {"known": known, "seen": seen, "unknown": max(0, seen - known)}


_OWNER_COVERAGE_SQL = """
WITH per AS (
  SELECT h.bot_id, h.user_id, sum(h.n) AS total, count(*) AS hours
    FROM bot_user_hours h
    JOIN managed_bots mb ON mb.bot_id = h.bot_id
   WHERE mb.added_by = $1 AND mb.deleted_at IS NULL
   GROUP BY h.bot_id, h.user_id
)
SELECT count(*) FILTER (WHERE total >= $2 AND hours >= $3) AS known,
       count(*) AS seen
  FROM per
"""


async def coverage_for_owner(pool, uid: int) -> dict:
    """То же по всем ботам владельца — для мини-аппа."""
    try:
        row = await pool.fetchrow(_OWNER_COVERAGE_SQL, int(uid), MIN_MESSAGES,
                                  MIN_DISTINCT_HOURS)
    except Exception:
        log.warning("subscriber_hours: охват владельца не посчитан", exc_info=True)
        return {"known": 0, "seen": 0, "unknown": 0}
    known, seen = int(row["known"] or 0), int(row["seen"] or 0)
    return {"known": known, "seen": seen, "unknown": max(0, seen - known)}


# ── Когда у аудитории утро ──────────────────────────────────────────────────
# Дневное окно: в него рассылка попадает, из него — будит или теряется в ночи.
DAY_FROM, DAY_TO = 9, 21

_AUDIENCE_SQL = """
SELECT user_id, sum(n) AS total, count(*) AS hours
  FROM bot_user_hours WHERE bot_id = $1 GROUP BY user_id
"""


async def audience_offsets(pool, bot_id: int) -> list[int]:
    """Смещения тех подписчиков бота, чьё время мы уже знаем."""
    try:
        rows = await pool.fetch(_AUDIENCE_SQL, int(bot_id))
    except Exception:
        log.warning("subscriber_hours: аудитория не прочитана", exc_info=True)
        return []
    out: list[int] = []
    for r in rows:
        if int(r["total"]) < MIN_MESSAGES or int(r["hours"]) < MIN_DISTINCT_HOURS:
            continue
        hist = await _hist_of(pool, bot_id, int(r["user_id"]))
        off = offset_from_hours(hist)
        if off is not None:
            out.append(off)
    return out


async def _hist_of(pool, bot_id: int, user_id: int) -> dict[int, int]:
    rows = await pool.fetch(
        "SELECT hour, n FROM bot_user_hours WHERE bot_id=$1 AND user_id=$2",
        int(bot_id), int(user_id))
    return {int(r["hour"]): int(r["n"]) for r in rows}


def awake_count(utc_hour: int, offsets, day=(DAY_FROM, DAY_TO)) -> int:
    """Сколько из них в этот час UTC бодрствует (день по их часам). ЧИСТАЯ."""
    lo, hi = int(day[0]) % 24, int(day[1]) % 24
    n = 0
    for off in offsets or ():
        h = (int(utc_hour) + int(off)) % 24
        if (lo <= h < hi) if lo < hi else (h >= lo or h < hi):
            n += 1
    return n


def best_delay_hours(now_utc_hour: int, offsets, day=(DAY_FROM, DAY_TO)) -> tuple[int, int, int]:
    """(через сколько часов, скольких застанем, сколько всего). ЧИСТАЯ.

    Перебираем ближайшие сутки по часам и берём час, когда бодрствует больше
    всего людей. При равенстве — РАНЬШЕ: ждать лишние десять часов ради того
    же охвата владелец не просил. Ноль значит «сейчас и есть лучшее время».
    """
    offsets = list(offsets or ())
    total = len(offsets)
    if not total:
        return 0, 0, 0
    best_delay, best_n = 0, awake_count(now_utc_hour, offsets, day)
    for delay in range(1, 24):
        n = awake_count((int(now_utc_hour) + delay) % 24, offsets, day)
        if n > best_n:
            best_delay, best_n = delay, n
    return best_delay, best_n, total
