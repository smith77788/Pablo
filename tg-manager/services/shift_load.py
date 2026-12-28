"""Изобретение №24 «Счётчик нагрузки смены».

Выгорание и ошибки видно заранее: человек, который за смену взял вдвое больше
диалогов, чем остальные, и ни разу не отошёл, ошибётся раньше других. Здесь
управляющий видит смену одним экраном (`/shift`):

* сколько диалогов у каждого за сутки;
* сколько из них тяжёлых (щит от грубого клиента, ``services/rude_shield``);
* сколько времени человек работает без перерыва.

Что здесь считается честно, а не «на глаз»:

* «без перерыва» — это **по активности в диалогах**, которые ведёт человек:
  промежуток больше ``BREAK_MIN`` минут считается перерывом. Экран так и
  пишет: по активности. Табеля и трекера рабочего времени у нас нет, и
  выдавать одно за другое нельзя;
* подсказка «кого разгрузить» появляется, только когда перекос **реальный**:
  у человека вдвое больше диалогов, чем в среднем по смене, и их хотя бы
  ``MIN_FOR_HINT``. Иначе подсказки нет вовсе — шум управляющему не нужен;
* экран только читает: ничего не переназначает сам. Решение за человеком.
"""
from __future__ import annotations

import logging
from html import escape

log = logging.getLogger(__name__)

WINDOW_H = 24          # окно смены
BREAK_MIN = 45         # промежуток, который считается перерывом
MIN_FOR_HINT = 6       # меньше этого числа диалогов — перекоса ещё нет
LONG_STRETCH_MIN = 240  # сколько минут подряд уже стоит назвать вслух

async def rows(pool, owner_id: int) -> list[dict]:
    """Нагрузка по людям за сутки: диалоги, тяжёлые, метки активности."""
    found = await pool.fetch(
        "SELECT assigned_user_id AS uid, count(*) AS dialogs,"
        "       count(*) FILTER (WHERE prefs->>'hard' = 'true') AS hard,"
        "       array_agg(last_at ORDER BY last_at) AS marks"
        "  FROM bot_sales_dialogs"
        " WHERE owner_id=$1 AND assigned_user_id IS NOT NULL"
        f"   AND last_at > now() - INTERVAL '{WINDOW_H} hours'"
        " GROUP BY assigned_user_id ORDER BY count(*) DESC", int(owner_id))
    out = []
    for r in found:
        out.append({"user_id": int(r["uid"]),
                    "dialogs": int(r["dialogs"] or 0),
                    "hard": int(r["hard"] or 0),
                    "stretch_min": stretch_minutes(list(r["marks"] or []))})
    return out


def stretch_minutes(marks: list) -> int:
    """Сколько минут подряд человек работал: промежуток > BREAK_MIN — перерыв."""
    stamps = [m for m in (marks or []) if m is not None]
    if len(stamps) < 2:
        return 0
    stamps.sort()
    best = 0.0
    start = stamps[0]
    prev = stamps[0]
    for mark in stamps[1:]:
        gap = (mark - prev).total_seconds() / 60.0
        if gap > BREAK_MIN:
            best = max(best, (prev - start).total_seconds() / 60.0)
            start = mark
        prev = mark
    best = max(best, (prev - start).total_seconds() / 60.0)
    return int(round(best))


def overloaded(rows_: list[dict]) -> list[int]:
    """Кого стоит разгрузить: вдвое больше, чем в среднем у ОСТАЛЬНЫХ.

    Среднее по всей смене сюда не годится: собственные диалоги человека сами
    тянут среднее вверх, и настоящий перекос так не ловится.
    """
    counted = [r for r in (rows_ or []) if r.get("dialogs")]
    if len(counted) < 2:
        return []
    out = []
    for r in counted:
        others = [o["dialogs"] for o in counted if o["user_id"] != r["user_id"]]
        if not others:
            continue
        avg = sum(others) / len(others)
        if r["dialogs"] >= MIN_FOR_HINT and r["dialogs"] >= 2 * avg:
            out.append(r["user_id"])
    return out


def _hours(minutes: int) -> str:
    m = max(0, int(minutes or 0))
    return f"{m} мин" if m < 60 else f"{m // 60} ч {m % 60:02d} мин"


def text(rows_: list[dict], names: dict[int, str] | None = None) -> str:
    """Экран смены. Если команды нет, так и говорим."""
    if not rows_:
        return ("👥 <b>Нагрузка смены</b>\n\n"
                "За сутки диалогов ни за кем не закреплено: закреплять их "
                "начинает щит от грубого клиента и передача диалога человеку.")
    names = names or {}
    out = ["👥 <b>Нагрузка смены</b> · за сутки\n",
           "«Без перерыва» считается <b>по активности в диалогах</b>: "
           f"промежуток больше {BREAK_MIN} минут — это перерыв. Табеля у нас нет.\n"]
    for r in rows_:
        who = escape(str(names.get(r["user_id"]) or r["user_id"]))
        line = f"• {who}: диалогов {r['dialogs']}, тяжёлых {r['hard']}"
        if r["stretch_min"] >= LONG_STRETCH_MIN:
            line += f", подряд {_hours(r['stretch_min'])}"
        out.append(line)
    heavy = overloaded(rows_)
    if heavy:
        who = ", ".join(escape(str(names.get(uid) or uid)) for uid in heavy)
        out.append(f"\n⚖️ Стоит разгрузить: {who} — диалогов вдвое больше, "
                   "чем в среднем по смене. Переназначать сам я ничего не буду.")
    return "\n".join(out)


async def names_of(pool, owner_id: int, ids: list[int]) -> dict[int, str]:
    """Имена людей команды: id без имени — тоже ответ, а не пустая строка."""
    if not ids:
        return {}
    try:
        from services import sales_team
        members = await sales_team.list_members(pool, int(owner_id))
    except Exception:
        log.info("shift_load: состав команды не прочитан", exc_info=True)
        return {}
    out: dict[int, str] = {}
    for m in members:
        uid = int(m.get("user_id") or 0)
        if uid in ids:
            out[uid] = str(m.get("name") or m.get("username") or uid)
    return out
