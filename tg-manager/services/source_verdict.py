"""Изобретение №42 «Вердикт по источнику за сутки».

Бюджет увеличивают на глаз: «вроде пошло». Через неделю оказывается, что
источник приводил людей, которые не отвечают и не покупают.

Здесь через сутки после первых переходов по каждому источнику стоит вердикт:
доливать, подождать или остановить. Вердикт считается **в сравнении с
остальными источниками** самого бизнеса.

Что здесь честно:

* вердикт ставится, **только когда разница не похожа на случайность**:
  используется та же проверка значимости, что у A/B-движка
  (`services/ab_engine._two_prop_z`), а не «на глаз»;
* мало людей — **вердикта нет вовсе**: сказано «подождите, пришло всего N»,
  и названо, сколько нужно. Это главный случай на сутках, и он не прячется;
* сравнение идёт с **остальными источниками того же бизнеса**, а не с
  отраслевыми цифрами;
* средняя сумма заказа считается **по валютам**;
* «доливать» — это про ответы и заказы, которые уже случились, а не про
  предсказание будущего, и экран это прямо говорит;
* первые сутки после перехода неполные: источник моложе суток помечен
  «рано», а не оценён.
"""
from __future__ import annotations

import logging
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

HOURS = 24
MIN_PEOPLE = 20         # меньше — вердикта не будет
Z_STRONG = 1.96         # привычный порог «не похоже на случайность»
WINDOW_DAYS = 30
SHOW = 6

GOOD = "pour"
WAIT = "wait"
STOP = "stop"
EARLY = "early"
THIN = "thin"

_LABEL = {
    GOOD: "🟢 Доливать",
    WAIT: "🟡 Подождать",
    STOP: "🔴 Остановить",
    EARLY: "⏳ Рано судить",
    THIN: "🤷 Данных мало",
}

_SQL = """
WITH first_touch AS (
  SELECT dv.user_id, MIN(dv.visited_at) AS at,
         (ARRAY_AGG(dv.link_id ORDER BY dv.visited_at))[1] AS link_id
    FROM deep_link_visits dv
    JOIN bot_deep_links dl ON dl.id = dv.link_id
    JOIN managed_bots mb ON mb.bot_id = dl.bot_id
   WHERE mb.added_by = $1
     AND dv.visited_at > NOW() - ($2 || ' days')::interval
   GROUP BY dv.user_id
)
SELECT dl.id AS link_id, dl.name,
       COUNT(*) AS people,
       MIN(ft.at) AS started,
       COUNT(*) FILTER (WHERE d.customer_chat_id IS NOT NULL) AS replied,
       COUNT(DISTINCT o.customer_chat_id) FILTER (WHERE o.id IS NOT NULL) AS buyers
  FROM first_touch ft
  JOIN bot_deep_links dl ON dl.id = ft.link_id
  LEFT JOIN bot_sales_dialogs d ON d.bot_id = dl.bot_id
       AND d.owner_id = $1 AND d.customer_chat_id = ft.user_id AND d.msg_count > 0
  LEFT JOIN bot_sales_orders o ON o.owner_id = $1
       AND o.customer_chat_id = ft.user_id AND o.status <> 'cancelled'
       AND o.created_at >= ft.at
 GROUP BY dl.id, dl.name
 ORDER BY people DESC
 LIMIT 20
"""

_MONEY_SQL = """
WITH first_touch AS (
  SELECT dv.user_id, MIN(dv.visited_at) AS at,
         (ARRAY_AGG(dv.link_id ORDER BY dv.visited_at))[1] AS link_id
    FROM deep_link_visits dv
    JOIN bot_deep_links dl ON dl.id = dv.link_id
    JOIN managed_bots mb ON mb.bot_id = dl.bot_id
   WHERE mb.added_by = $1
     AND dv.visited_at > NOW() - ($2 || ' days')::interval
   GROUP BY dv.user_id
)
SELECT ft.link_id, o.currency, COUNT(*) AS orders, SUM(o.total_cents) AS cents
  FROM first_touch ft
  JOIN bot_sales_orders o ON o.owner_id = $1
       AND o.customer_chat_id = ft.user_id AND o.status <> 'cancelled'
       AND o.created_at >= ft.at
 GROUP BY ft.link_id, o.currency
"""


def _hours_since(at, now=None) -> float:
    import datetime as _dt
    if at is None:
        return 0.0
    now = now or _dt.datetime.now(_dt.timezone.utc)
    return (now - at).total_seconds() / 3600


def rest_of(rows: list[dict], link_id: int) -> tuple[int, int, int]:
    """Остальные источники одной кучей: (люди, ответившие, купившие). ЧИСТАЯ."""
    people = replied = buyers = 0
    for row in rows:
        if int(row["link_id"]) == int(link_id):
            continue
        people += int(row.get("people") or 0)
        replied += int(row.get("replied") or 0)
        buyers += int(row.get("buyers") or 0)
    return people, replied, buyers


def verdict(row: dict, rest: tuple[int, int, int], hours: float) -> str:
    """Вердикт по источнику. ЧИСТАЯ.

    Сутки не прошли — «рано». Людей мало — «данных мало». Дальше решает
    значимость разницы с остальными источниками, а не желание ответить.
    """
    from services.ab_engine import _two_prop_z
    people = int(row.get("people") or 0)
    if hours < HOURS:
        return EARLY
    if people < MIN_PEOPLE:
        return THIN
    rest_people, rest_replied, rest_buyers = rest
    if rest_people < MIN_PEOPLE:
        return THIN
    buyers = int(row.get("buyers") or 0)
    replied = int(row.get("replied") or 0)
    z_buy = _two_prop_z(people, buyers, rest_people, rest_buyers)
    z_reply = _two_prop_z(people, replied, rest_people, rest_replied)
    if z_buy >= Z_STRONG or (buyers and z_reply >= Z_STRONG):
        return GOOD
    if z_buy <= -Z_STRONG or (not buyers and z_reply <= -Z_STRONG):
        return STOP
    return WAIT


def average_order(money: dict[str, dict]) -> dict[str, int]:
    """Средняя сумма заказа ПО ВАЛЮТАМ. ЧИСТАЯ."""
    out = {}
    for code, data in (money or {}).items():
        orders = int(data.get("orders") or 0)
        if orders > 0:
            out[code] = int(int(data.get("cents") or 0) / orders)
    return out


async def report(pool, owner_id: int, days: int = WINDOW_DAYS,
                 now=None) -> list[dict]:
    """Вердикт по каждому источнику владельца."""
    rows = [dict(r) for r in
            await pool.fetch(_SQL, int(owner_id), str(int(days)))]
    money: dict[int, dict[str, dict]] = {}
    for row in await pool.fetch(_MONEY_SQL, int(owner_id), str(int(days))):
        data = dict(row)
        slot = money.setdefault(int(data["link_id"]), {})
        code = (data.get("currency") or "?").upper()
        slot[code] = {"orders": int(data.get("orders") or 0),
                      "cents": int(data.get("cents") or 0)}
    out = []
    for row in rows:
        hours = _hours_since(row.get("started"), now)
        link_id = int(row["link_id"])
        out.append({
            "link_id": link_id, "name": str(row.get("name") or ""),
            "people": int(row.get("people") or 0),
            "replied": int(row.get("replied") or 0),
            "buyers": int(row.get("buyers") or 0),
            "hours": hours,
            "verdict": verdict(row, rest_of(rows, link_id), hours),
            "average": average_order(money.get(link_id, {})),
        })
    return out


def _money(cents: int, code: str) -> str:
    return f"{cents / 100:,.0f}".replace(",", " ") + (f" {code}" if code else "")


def report_text(rows: list[dict]) -> str:
    """Экран вердиктов. Нехватка данных не прячется."""
    if not rows:
        return ("<b>⚖️ Вердикт по источникам</b>\n\nПо ссылкам кампаний пока "
                "никто не приходил — судить не о чем.")
    L = ["<b>⚖️ Вердикт по источникам</b>", ""]
    for row in rows[:SHOW]:
        L.append(f"{_LABEL.get(row['verdict'], '')} <b>"
                 + escape(row["name"] or "без названия") + "</b>")
        L.append(f"• пришло {row['people']}, написали {row['replied']}, "
                 f"купили {row['buyers']}")
        if row["average"]:
            L.append("• средний заказ: "
                     + "; ".join(_money(v, k)
                                 for k, v in sorted(row["average"].items())))
        if row["verdict"] == EARLY:
            L.append(f"• прошло меньше суток ({row['hours']:.0f} ч) — "
                     "первые часы неполные, сужу через сутки")
        elif row["verdict"] == THIN:
            L.append(f"• людей слишком мало для вывода: нужно хотя бы "
                     f"{MIN_PEOPLE} с источника и столько же с остальных")
        elif row["verdict"] == WAIT:
            L.append("• от остальных источников отличается не больше, чем "
                     "бывает от случайности")
        L.append("")
    L.append("Сравниваю с <b>вашими же</b> остальными источниками и ставлю "
             "вердикт, только когда разница не похожа на случайность. Это про "
             "ответы и заказы, которые уже случились, а не предсказание "
             "будущего.")
    return "\n".join(L)
