"""Изобретение №34 «Смена по прогнозу».

Смены ставят «как привыкли»: поровну, по будням, с девяти. А клиенты приходят
волнами, и в чужие часы сидят лишние люди, в свои — никого.

Здесь расписание на неделю считается из прогноза диалогов по часам и из того,
сколько диалогов человек этого бизнеса **на самом деле** вытягивал за час.

Что здесь честно:

* прогноз — среднее по прошлым неделям, и он назван прогнозом: праздник,
  реклама или вирусный пост его ломают, и экран это говорит;
* «сколько человек нужно» считается от **измеренной** нагрузки: максимум
  диалогов, который человек этого бизнеса правда вёл за час. Нормы из
  воздуха здесь нет;
* нагрузку не измерить — расписание не строится вовсе, и сказано почему;
* если людей в команде меньше, чем нужно по прогнозу, это **сказано прямо**,
  а не спрятано делением поровну;
* час, в который клиентов почти не бывает, в смену не ставится: держать
  человека там не за что;
* расписание ничего не назначает само: это предложение управляющему.
"""
from __future__ import annotations

import logging
import math
from typing import Optional

log = logging.getLogger(__name__)

WEEKS = 8
MIN_DIALOGS = 1.0       # меньше одного диалога в час — смену не ставим
MAX_PEOPLE = 20
DOW = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота",
       "Воскресенье")


def forecast(cells: dict[tuple[int, int], dict], weeks: int = WEEKS) -> dict:
    """Ожидаемое число диалогов в каждый час недели. ЧИСТАЯ."""
    weeks = max(1, int(weeks))
    out: dict[tuple[int, int], float] = {}
    for slot, cell in (cells or {}).items():
        out[slot] = round(float(cell.get("dialogs") or 0) / weeks, 2)
    return out


async def measured_capacity(pool, owner_id: int, days: int = 56) -> Optional[float]:
    """Сколько диалогов человек этого бизнеса правда вёл за час.

    Берём максимум по часам: это предел, который люди уже выдерживали. Нет
    данных — None, и тогда расписание не строится.
    """
    rows = await pool.fetch(
        "SELECT assigned_user_id, date_trunc('hour', last_at) AS h,"
        "       COUNT(*) AS n FROM bot_sales_dialogs"
        " WHERE owner_id=$1 AND assigned_user_id IS NOT NULL"
        f" AND last_at > NOW() - ($2 || ' days')::interval"
        " GROUP BY 1, 2 ORDER BY n DESC LIMIT 50", int(owner_id), str(int(days)))
    counts = [int(dict(r)["n"]) for r in rows]
    if not counts:
        return None
    return float(max(counts))


def people_needed(expected: float, capacity: float) -> int:
    """Сколько человек нужно в час. ЧИСТАЯ."""
    if expected < MIN_DIALOGS or capacity <= 0:
        return 0
    return min(MAX_PEOPLE, max(1, math.ceil(expected / capacity)))


def plan(expected: dict, capacity: Optional[float], team: int) -> list[dict]:
    """Расписание на неделю: по часу на строку. ЧИСТАЯ.

    `short` — в этот час людей нужно больше, чем есть в команде. Это не
    прячется: иначе расписание врёт, что всё покрыто.
    """
    if not capacity:
        return []
    out = []
    for slot in sorted(expected):
        need = people_needed(expected[slot], capacity)
        if not need:
            continue
        out.append({"dow": slot[0], "hour": slot[1],
                    "expected": expected[slot], "need": need,
                    "short": max(0, need - int(team)) if team else need})
    return out


def _runs(rows: list[dict]) -> list[dict]:
    """Соседние часы с одинаковой потребностью — одним отрезком. ЧИСТАЯ."""
    out: list[dict] = []
    for row in rows:
        last = out[-1] if out else None
        if (last and last["dow"] == row["dow"] and last["need"] == row["need"]
                and last["to"] == row["hour"] - 1):
            last["to"] = row["hour"]
            last["short"] = max(last["short"], row["short"])
            continue
        out.append({"dow": row["dow"], "from": row["hour"], "to": row["hour"],
                    "need": row["need"], "short": row["short"]})
    return out


def runs(rows: list[dict]) -> list[dict]:
    """Отрезки смены (публичное имя для `_runs`). ЧИСТАЯ.

    Мини-аппу нужны те же отрезки, что бот печатает словами: склеит часы сам
    экран — и два интерфейса начнут предлагать разные смены.
    """
    return _runs(rows)


def span_text(run: dict) -> str:
    """«09:00–13:00» или «09:00». ЧИСТАЯ: подпись одна на бота и мини-апп."""
    if int(run.get("to", 0)) > int(run.get("from", 0)):
        return f"{int(run['from']):02d}:00–{int(run['to']) + 1:02d}:00"
    return f"{int(run['from']):02d}:00"


def plan_text(rows: list[dict], capacity: Optional[float], team: int,
              weeks: int = WEEKS) -> str:
    """Расписание словами управляющего."""
    if capacity is None:
        return ("<b>🗓 Смена по прогнозу</b>\n\nПока не из чего считать: ни один "
                "диалог не был закреплён за человеком, поэтому я не знаю, "
                "сколько диалогов ваш человек вытягивает за час. Норму из "
                "воздуха я не возьму — поработайте со сменой, и расписание "
                "посчитается само.")
    if not rows:
        return ("<b>🗓 Смена по прогнозу</b>\n\nЗа прошлые недели клиентов было "
                "слишком мало, чтобы ставить смены по часам.")
    L = ["<b>🗓 Смена по прогнозу</b>", "",
         f"Считаю по {weeks} прошлым неделям. Один человек у вас вытягивал до "
         f"{capacity:.0f} диалогов в час — это ваш же измеренный предел, не норма "
         "из воздуха.", ""]
    day = -1
    for run in _runs(rows):
        if run["dow"] != day:
            day = run["dow"]
            L.append(f"<b>{DOW[day]}</b>")
        span = (f"{run['from']:02d}:00–{run['to'] + 1:02d}:00"
                if run["to"] > run["from"] else f"{run['from']:02d}:00")
        line = f"• {span} — {run['need']} чел."
        if run["short"]:
            line += f" (не хватает {run['short']})"
        L.append(line)
    short = [r for r in rows if r["short"]]
    L.append("")
    if short:
        L.append(f"В команде {team} чел., и в {len(short)} часах недели этого по "
                 "прогнозу мало. Я не делю людей поровну, чтобы спрятать нехватку: "
                 "часы названы прямо.")
    L.append("Это <b>прогноз по прошлым неделям</b>, а не обещание: праздник, "
             "реклама или вирусный пост его ломают. Расписание ничего не "
             "назначает само — ставить смены вам.")
    return "\n".join(L)


async def report(pool, owner_id: int) -> dict:
    """Расписание владельца целиком."""
    from services import hour_map, sales_team
    persona = await hour_map.persona_of(pool, int(owner_id))
    offset = hour_map._tz_offset(persona)
    cells = await hour_map.raw_counts(pool, int(owner_id), offset,
                                      days=WEEKS * 7)
    expected = forecast(cells, WEEKS)
    capacity = await measured_capacity(pool, int(owner_id), days=WEEKS * 7)
    try:
        team = len(await sales_team.list_members(pool, int(owner_id))) or 1
    except Exception:
        log.debug("shift_plan: команда не прочитана", exc_info=True)
        team = 1
    return {"rows": plan(expected, capacity, team), "capacity": capacity,
            "team": team, "expected": expected}


def digest_text(data: dict) -> str:
    return plan_text(data.get("rows") or [], data.get("capacity"),
                     int(data.get("team") or 0))
