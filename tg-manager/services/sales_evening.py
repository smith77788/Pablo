"""Вечерний итог продавца: сколько заработал, что упустил и чего не хватило.

ЗАЧЕМ. Бот продаёт сам, и владелец быстро перестаёт понимать, что он делает. Раз
в день приходит одно короткое сообщение: заказы и деньги, кто ждёт ответа, чего
спрашивали, а в прайсе нет. Недельные цифры считает sales_director, здесь только
сегодня и только то, на что можно нажать.

ПРАВИЛА. Пустой день не присылаем. Выключается кнопкой в самом сообщении. Чужая
валюта не складывается. Без ИИ.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

CALLBACK_MUTE = "sh:quiet"
MSK = timezone(timedelta(hours=3))
HOUR_FROM, HOUR_TO = 20, 23       # по Москве: итог дня, а не ночное уведомление
BATCH = 200

_DUE = """
INSERT INTO sales_evening(owner_id, sent_on)
SELECT p.owner_id, $1::date FROM bot_sales_personas p LEFT JOIN sales_evening e ON e.owner_id=p.owner_id
WHERE p.is_active AND NOT COALESCE(e.muted, FALSE) AND e.sent_on IS DISTINCT FROM $1::date
GROUP BY p.owner_id ORDER BY p.owner_id LIMIT $2
ON CONFLICT (owner_id) DO UPDATE SET sent_on=EXCLUDED.sent_on
WHERE sales_evening.sent_on IS DISTINCT FROM EXCLUDED.sent_on AND NOT sales_evening.muted
RETURNING owner_id
"""


def text(day: dict) -> str:
    """Итог дня словами. Пусто — писать не о чем. ЧИСТАЯ.

    day — {sums: [(копейки, валюта, заказов)], waiting, talks, missing: [{phrase, people}], forgotten}."""
    from bot.utils.fmt import plural
    from services.bot_sales_persona import format_price
    if not (day["sums"] or day["waiting"] or day["talks"] or day["missing"]):
        return ""
    out = ["🌙 <b>Итог дня</b>\n"]
    if day["sums"]:
        n = sum(s[2] for s in day["sums"])
        out.append(f"💰 {n} {plural(n, 'заказ', 'заказа', 'заказов')} на " + " и ".join(format_price(c, cur) for c, cur, _n in day["sums"]))
    elif day["talks"]:
        out.append("💬 Писали: {0} {1}, заказов сегодня нет".format(day["talks"], plural(day["talks"], "человек", "человека", "человек")))
    if day["waiting"]:
        out.append(f"⏳ Ждут вашего подтверждения: {day['waiting']}")
    if day["missing"]:
        out.append("🔎 Спрашивали, а в прайсе нет: " + ", ".join(
            f"{html.escape(m['phrase'][:40])}" + (f" ({m['people']})" if m["people"] > 1 else "") for m in day["missing"][:3]))
    if day["forgotten"]:
        out.append(f"💸 Без ответа в переписке: {day['forgotten']}")
    return "\n".join(out)


async def read(pool, owner_id: int) -> dict:
    """Цифры за последние сутки."""
    from services import sales_demand
    since = "created_at > now() - INTERVAL '1 day'"
    sums = await pool.fetch(
        f"SELECT currency, SUM(total_cents) AS cents, COUNT(*) AS n FROM bot_sales_orders WHERE owner_id=$1 AND {since} "
        "AND status IN ('confirmed','shipping','done') GROUP BY currency ORDER BY n DESC", int(owner_id))
    row = await pool.fetchrow(
        "SELECT (SELECT COUNT(*) FROM bot_sales_orders WHERE owner_id=$1 AND status='new' AND created_at > now() - INTERVAL '7 days') AS waiting, "
        "(SELECT COUNT(*) FROM bot_sales_dialogs WHERE owner_id=$1 AND last_at > now() - INTERVAL '1 day') AS talks, "
        "(SELECT COUNT(*) FROM sales_forgotten WHERE owner_id=$1 AND status='new') AS forgotten", int(owner_id))
    return {"sums": [(int(r["cents"] or 0), r["currency"], int(r["n"])) for r in sums], "waiting": int(row["waiting"]),
            "talks": int(row["talks"]), "forgotten": int(row["forgotten"]),
            "missing": await sales_demand.top(pool, int(owner_id), days=1, limit=3)}


def buttons(day: dict) -> list[list[dict]]:
    rows = [[{"text": "💸 Ответить забытым", "callback_data": "fm:o"}]] if day["forgotten"] else []
    return rows + [[{"text": "🛍 Мой магазин", "callback_data": "sh:my"}], [{"text": "🔕 Не присылать итог", "callback_data": CALLBACK_MUTE}]]


async def mute(pool, owner_id: int) -> None:
    await pool.execute("INSERT INTO sales_evening(owner_id, muted) VALUES($1, TRUE) "
                       "ON CONFLICT (owner_id) DO UPDATE SET muted=TRUE", int(owner_id))


async def unmute(pool, owner_id: int) -> None:
    """Снова присылать итог дня.

    Выключатель был односторонним: кнопка в самом сообщении гасила итог
    навсегда, а включить его обратно было негде — ни в боте, ни в мини-аппе.
    Владелец, нажавший «не присылать» один раз, терял дневную сводку
    насовсем (замысел 8 docs/INTENT.md).
    """
    await pool.execute("INSERT INTO sales_evening(owner_id, muted) VALUES($1, FALSE) "
                       "ON CONFLICT (owner_id) DO UPDATE SET muted=FALSE", int(owner_id))


async def state(pool, owner_id: int) -> dict:
    """Присылается ли итог и когда приходил в последний раз."""
    row = await pool.fetchrow(
        "SELECT muted, sent_on FROM sales_evening WHERE owner_id=$1", int(owner_id))
    return {"muted": bool(row["muted"]) if row else False,
            "sent_on": row["sent_on"].isoformat() if row and row["sent_on"] else None}


async def run_sweep(pool, http, now: datetime | None = None) -> int:
    """Раз в день каждому, у кого было что считать. День занимается заранее: второй раз не придёт."""
    from services import bot_api, sales_desk
    here = (now or datetime.now(timezone.utc)).astimezone(MSK)
    token = sales_desk._main_token()
    if not HOUR_FROM <= here.hour < HOUR_TO or not token:
        return 0
    n = 0
    for r in await pool.fetch(_DUE, here.date(), BATCH):
        try:
            day = await read(pool, r["owner_id"])
            said = text(day)
            if said:
                await bot_api.send_message(http, token, r["owner_id"], said, reply_markup={"inline_keyboard": buttons(day)})
                n += 1
        except Exception:
            log.warning("sales_evening: итог не отправлен owner=%s", r["owner_id"], exc_info=True)
    return n
