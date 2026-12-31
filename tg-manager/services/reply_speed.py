"""Сколько мы заставляем клиента ждать: время первого ответа.

ЗАЧЕМ. Продукт знает, кто ждёт ответа прямо сейчас (инбокс, «ждут ответа»),
но не знает, насколько быстро владелец и его команда отвечают ВООБЩЕ. А это
то число, которое решает продажу: человек, написавший «сколько стоит?», через
час уже пишет конкуренту. Увидеть его было негде, и улучшать — нечего.

КАК СЧИТАЕМ. Обращение — входящее сообщение, перед которым в этом же
разговоре час никто ничего не писал (GAP_MINUTES): продолжение разговора
временем ПЕРВОГО ответа не является. Время обращения — до первого нашего
исходящего после него.

ЧЕСТНОСТЬ. Исходящие видны только там, где их хранит сам продукт: Хранилище
(бизнес-аккаунт) и релей бота. Ответ аккаунтом флота идёт из самого Telegram —
его не видит никто, и считать такие разговоры «без ответа» значит соврать в
свою же пользу. Поэтому аккаунты флота в расчёт не входят вовсе, и продукт
обязан это сказать там, где показывает число.

В медиану не входят обращения без ответа и ответы позднее ANSWER_LIMIT_H.
Это разные состояния: новое ожидание, просроченное ожидание и уже
полученный поздний ответ; отчёт не подменяет их одним «ждут ответа».
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

WINDOW_DAYS = 14
GAP_MINUTES = 60          # столько тишины отделяет новое обращение от продолжения
ANSWER_LIMIT_H = 48       # дольше — это не «медленно», а «не отвечено»
MIN_CASES = 5             # меньше — это не медиана, а пара случаев
# Порог «медленно»: за час горячий интерес остывает, и дальше человек пишет
# уже не нам. Быстрее — продукту сказать нечего, и он молчит.
SLOW_MEDIAN_MINUTES = 60

# One gap of timing-only lookback lets LAG distinguish a continuation
# across the lower window boundary. Only asks in WINDOW_DAYS are counted.
_SQL = f"""
WITH m AS (
    SELECT 'vault:' || v.chat_id::text AS conv, v.direction,
           COALESCE(v.msg_date, v.created_at) AS at
      FROM vault_messages v
     WHERE v.owner_id = $1 AND NOT v.is_deleted
       AND COALESCE(v.msg_date, v.created_at) > now() - INTERVAL '{WINDOW_DAYS} days' - INTERVAL '{GAP_MINUTES} minutes'
    UNION ALL
    SELECT 'relay:' || s.id::text AS conv, r.direction, r.created_at AS at
      FROM relay_messages r
      JOIN relay_sessions s ON s.id = r.session_id
      JOIN managed_bots b ON b.bot_id = s.bot_id
     WHERE b.added_by = $1
       AND r.created_at > now() - INTERVAL '{WINDOW_DAYS} days' - INTERVAL '{GAP_MINUTES} minutes'
), seq AS (
    SELECT conv, direction, at,
           LAG(at) OVER (PARTITION BY conv ORDER BY at) AS prev_at
      FROM m
), asks AS (
    SELECT conv, at
      FROM seq
     WHERE direction = 'in'
       AND at > now() - INTERVAL '{WINDOW_DAYS} days'
       AND (prev_at IS NULL
            OR at - prev_at > INTERVAL '{GAP_MINUTES} minutes')
)
SELECT a.conv, a.at, now() AS observed_at,
       (SELECT MIN(x.at) FROM m x
         WHERE x.conv = a.conv AND x.direction = 'out' AND x.at > a.at) AS answered_at
  FROM asks a
"""


def _minutes(a, b) -> float | None:
    try:
        return max((b - a).total_seconds() / 60.0, 0.0)
    except Exception:
        return None


def _waiting_age(at, observed_at) -> float | None:
    """An impossible/future or missing time is not evidence of a fresh wait."""
    try:
        age = (observed_at - at).total_seconds() / 60.0
    except Exception:
        return None
    return age if age >= 0 else None


def summarize(rows) -> dict | None:
    """Строки «обращение → первый ответ» → медиана, доля быстрых, без ответа.

    None — считать не по чему: пара случаев медианой не является, и назвать
    её «скоростью ответа» значит выдать случайность за свойство.
    Чистая функция.
    """
    waits: list[float] = []
    unanswered = 0  # legacy count of all exclusions: no answer or very late answer
    waiting_within_limit = waiting_overdue = late_answered = waiting_age_unknown = 0
    for r in rows or []:
        at, answered = r.get("at"), r.get("answered_at")
        if answered is None:
            unanswered += 1
            age = _waiting_age(at, r.get("observed_at"))
            if age is None:
                waiting_age_unknown += 1
            elif age > ANSWER_LIMIT_H * 60:
                waiting_overdue += 1
            else:
                waiting_within_limit += 1
            continue
        mins = _minutes(at, answered)
        if mins is None:
            continue
        if mins > ANSWER_LIMIT_H * 60:
            # A late answer has arrived; it is not a currently waiting client.
            unanswered += 1
            late_answered += 1
            continue
        waits.append(mins)
    if len(waits) < MIN_CASES:
        return None
    waits.sort()
    mid = len(waits) // 2
    median = waits[mid] if len(waits) % 2 else (waits[mid - 1] + waits[mid]) / 2
    fast = sum(1 for w in waits if w <= 15)
    slow = sum(1 for w in waits if w > 240)
    return {
        "cases": len(waits),
        "median_minutes": round(median, 1),
        "fast_share": round(fast * 100.0 / len(waits), 1),
        "slow": slow,
        "unanswered": unanswered,
        "waiting_within_limit": waiting_within_limit,
        "waiting_overdue": waiting_overdue,
        "late_answered": late_answered,
        "waiting_age_unknown": waiting_age_unknown,
    }


async def measure(pool, owner_id: int) -> dict | None:
    """Скорость первого ответа за окно. None — сбой или считать не по чему."""
    try:
        rows = await pool.fetch(_SQL, int(owner_id))
    except Exception:
        log.exception("reply_speed.measure owner=%s", owner_id)
        return None
    return summarize([dict(r) for r in (rows or [])])


def human(minutes) -> str:
    """Минуты словами: «12 минут», «3 часа», «2 дня»."""
    try:
        m = float(minutes)
    except (TypeError, ValueError):
        return ""
    if m < 90:
        n = int(round(m))
        return f"{n} " + ("минута" if n % 10 == 1 and n % 100 != 11
                          else "минуты" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14
                          else "минут")
    if m < 36 * 60:
        n = int(round(m / 60))
        return f"{n} " + ("час" if n % 10 == 1 and n % 100 != 11
                          else "часа" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14
                          else "часов")
    n = int(round(m / 1440))
    return f"{n} " + ("день" if n % 10 == 1 and n % 100 != 11
                      else "дня" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14
                      else "дней")


def note(stat: dict) -> str:
    """Словами, с прямой оговоркой о том, чего мы не видим."""
    if not stat:
        return ""
    tail = ""
    if stat.get("unanswered"):
        # Older summaries carry only the combined exclusion count. Do not
        # invent a waiting age or imply an already answered case is outstanding.
        parts = (
            ("waiting_within_limit", f"ещё ждут ответа до {ANSWER_LIMIT_H} ч"),
            ("waiting_overdue", f"без ответа более {ANSWER_LIMIT_H} ч"),
            ("late_answered", f"ответ уже получен позже {ANSWER_LIMIT_H} ч"),
            ("waiting_age_unknown", "давность ожидания неизвестна"),
        )
        if (all(k in stat for k, _ in parts)
                and sum(stat[k] for k, _ in parts) == stat["unanswered"]):
            tail = " Вне медианы: " + "; ".join(
                f"{label}: {stat[k]}" for k, label in parts if stat[k]) + "."
        else:
            tail = (f" Обращений вне медианы: {stat['unanswered']} "
                    f"(без ответа либо с ответом позже {ANSWER_LIMIT_H} ч).")
    return (f"Медиана первого ответа — {human(stat['median_minutes'])} "
            f"по {stat['cases']} обращениям за {WINDOW_DAYS} дней; за 15 минут "
            f"отвечено {stat['fast_share']}%." + tail
            + " Считаем только Хранилище и релей бота: ответ аккаунтом флота "
              "идёт из самого Telegram, и его не видит никто.")
