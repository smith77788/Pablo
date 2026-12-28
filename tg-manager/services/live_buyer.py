"""Изобретение №39 «Цена живого покупателя».

Рекламу покупают за подписчика: пришло тысяча — отчёт красивый. Через неделю
половина заблокировала бота, написали двадцать, купили двое, и никто этого не
сводит.

Здесь по каждой ссылке кампании видна вся цепочка: пришло → осталось через
семь дней → написали → купили → почём. И цена не подписчика, а **живого
покупателя**.

Что здесь честно:

* человек принадлежит ссылке, по которой пришёл **впервые** — иначе одного
  человека посчитают три кампании;
* «остался» — это не домысел: человек **не заблокировал бота** и прошло уже
  семь дней. Пришедшие вчера в эту долю не идут вовсе, и так и сказано;
* «написал» — настоящий диалог с продавцом, а не просто нажатие /start;
* покупки — неотменённые заказы, суммы **по валютам**, без смешивания;
* цена живого покупателя считается, **только если владелец сам сказал
  расход**: сама система не знает, сколько стоила реклама, и не выдумывает;
* ноль покупателей при потраченных деньгах так и назван: цена неизвестна,
  потому что покупателя не было.
"""
from __future__ import annotations

import json
import logging
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

SETTLE_DAYS = 7         # через сколько дней спрашиваем «остался ли»
WINDOW_DAYS = 90
SHOW = 6
SPEND_KEY = "link_spend:%s"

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
SELECT dl.id AS link_id, dl.name, dl.bot_id,
       COUNT(*) AS came,
       COUNT(*) FILTER (WHERE ft.at < NOW() - ($3 || ' days')::interval) AS settled,
       COUNT(*) FILTER (WHERE ft.at < NOW() - ($3 || ' days')::interval
                          AND NOT COALESCE(bu.is_blocked, FALSE)
                          AND bu.user_id IS NOT NULL) AS stayed,
       COUNT(*) FILTER (WHERE d.customer_chat_id IS NOT NULL) AS wrote
  FROM first_touch ft
  JOIN bot_deep_links dl ON dl.id = ft.link_id
  LEFT JOIN bot_users bu ON bu.bot_id = dl.bot_id AND bu.user_id = ft.user_id
  LEFT JOIN bot_sales_dialogs d ON d.bot_id = dl.bot_id
       AND d.customer_chat_id = ft.user_id AND d.msg_count > 0
 GROUP BY dl.id, dl.name, dl.bot_id
 ORDER BY came DESC
 LIMIT 20
"""

_ORDERS_SQL = """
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
SELECT ft.link_id, o.currency, COUNT(DISTINCT o.customer_chat_id) AS buyers,
       SUM(o.total_cents) AS cents
  FROM first_touch ft
  JOIN bot_sales_orders o ON o.customer_chat_id = ft.user_id
       AND o.owner_id = $1 AND o.status <> 'cancelled'
       AND o.created_at >= ft.at
 GROUP BY ft.link_id, o.currency
"""


async def spend(pool, owner_id: int) -> dict[int, dict]:
    """Расход по ссылкам — только то, что владелец сказал сам."""
    from database import db
    raw = await db.get_platform_setting(pool, SPEND_KEY % int(owner_id))
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    out: dict[int, dict] = {}
    if isinstance(data, dict):
        for key, value in data.items():
            try:
                out[int(key)] = {"cents": int(value.get("cents") or 0),
                                 "currency": str(value.get("currency") or "")}
            except (AttributeError, TypeError, ValueError):
                continue
    return out


async def set_spend(pool, owner_id: int, link_id: int, cents: int,
                    currency: str) -> None:
    """Владелец сказал, сколько стоила реклама по этой ссылке."""
    from database import db
    current = await spend(pool, int(owner_id))
    current[int(link_id)] = {"cents": int(cents), "currency": str(currency or "")}
    await db.set_platform_setting(
        pool, SPEND_KEY % int(owner_id),
        json.dumps({str(k): v for k, v in current.items()}, ensure_ascii=False))


def cost_per_buyer(spent_cents: int, buyers: int) -> Optional[int]:
    """Цена живого покупателя. ЧИСТАЯ. Нет покупателей — цены нет."""
    if spent_cents <= 0 or buyers <= 0:
        return None
    return int(spent_cents / buyers)


def stayed_share(stayed: int, settled: int) -> Optional[float]:
    """Доля оставшихся — только среди тех, кому уже есть семь дней. ЧИСТАЯ."""
    if settled <= 0:
        return None
    return stayed / settled


async def report(pool, owner_id: int, days: int = WINDOW_DAYS) -> list[dict]:
    """Цепочка по каждой ссылке кампании."""
    rows = await pool.fetch(_SQL, int(owner_id), str(int(days)), str(SETTLE_DAYS))
    orders = await pool.fetch(_ORDERS_SQL, int(owner_id), str(int(days)))
    money: dict[int, dict] = {}
    for row in orders:
        data = dict(row)
        slot = money.setdefault(int(data["link_id"]), {"buyers": 0, "money": {}})
        slot["buyers"] += int(data["buyers"] or 0)
        code = (data.get("currency") or "?").upper()
        slot["money"][code] = slot["money"].get(code, 0) + int(data.get("cents") or 0)
    spent = await spend(pool, int(owner_id))
    out = []
    for row in rows:
        data = dict(row)
        link_id = int(data["link_id"])
        paid = money.get(link_id, {"buyers": 0, "money": {}})
        cost = spent.get(link_id) or {}
        out.append({
            "link_id": link_id, "name": str(data.get("name") or ""),
            "came": int(data["came"] or 0), "settled": int(data["settled"] or 0),
            "stayed": int(data["stayed"] or 0), "wrote": int(data["wrote"] or 0),
            "buyers": int(paid["buyers"]), "money": paid["money"],
            "spent_cents": int(cost.get("cents") or 0),
            "spent_currency": str(cost.get("currency") or ""),
            "per_buyer": cost_per_buyer(int(cost.get("cents") or 0),
                                        int(paid["buyers"])),
            "share": stayed_share(int(data["stayed"] or 0), int(data["settled"] or 0)),
        })
    return out


def _money(cents: int, code: str) -> str:
    return f"{cents / 100:,.0f}".replace(",", " ") + (f" {code}" if code else "")


def report_text(rows: list[dict]) -> str:
    """Экран «цена живого покупателя»."""
    if not rows:
        return ("<b>🎯 Цена живого покупателя</b>\n\nПо ссылкам кампаний пока "
                "никто не приходил. Сделайте ссылку с меткой в разделе ботов — "
                "и цепочка посчитается сама.")
    L = ["<b>🎯 Цена живого покупателя</b>", ""]
    for row in rows[:SHOW]:
        L.append(f"<b>{escape(row['name'] or 'без названия')}</b>")
        line = f"• пришло {row['came']}"
        if row["share"] is None:
            line += f"; осталось — ещё рано считать (нет и {SETTLE_DAYS} дней)"
        else:
            line += (f"; через {SETTLE_DAYS} дней осталось {row['stayed']} "
                     f"из {row['settled']} ({row['share'] * 100:.0f}%)")
        line += f"; написали {row['wrote']}; купили {row['buyers']}"
        L.append(line)
        if row["money"]:
            L.append("• принесли: "
                     + "; ".join(_money(v, k) for k, v in sorted(row["money"].items())))
        if row["spent_cents"] and row["per_buyer"]:
            L.append("• живой покупатель обошёлся в "
                     + _money(row["per_buyer"], row["spent_currency"])
                     + " (вы сказали расход "
                     + _money(row["spent_cents"], row["spent_currency"]) + ")")
        elif row["spent_cents"]:
            L.append("• покупателей не было, поэтому цена живого покупателя "
                     "неизвестна: делить не на что. Потрачено "
                     + _money(row["spent_cents"], row["spent_currency"]))
        else:
            L.append("• расход по этой ссылке вы не называли — цену покупателя "
                     "я не выдумываю")
        L.append("")
    L.append("Человек засчитан ссылке, по которой пришёл впервые. «Остался» — "
             "не заблокировал бота; те, кто пришёл меньше недели назад, в эту "
             "долю не идут. Суммы по валютам, заказы — неотменённые.")
    return "\n".join(L)


def parse_spend(said: str) -> Optional[tuple[int, str]]:
    """«1500 грн» → (150000, 'UAH'). ЧИСТАЯ. Непонятое — None."""
    import re
    raw = " ".join(str(said or "").split())
    m = re.search(r"(\d[\d\s]*)([.,](\d{1,2}))?", raw)
    if not m:
        return None
    digits = re.sub(r"\s+", "", m.group(1) or "")
    if not digits:
        return None
    cents = int(digits) * 100 + int((m.group(3) or "0").ljust(2, "0"))
    low = raw.lower()
    codes = {"грн": "UAH", "₴": "UAH", "руб": "RUB", "₽": "RUB", "$": "USD",
             "usd": "USD", "€": "EUR", "eur": "EUR", "zł": "PLN", "₸": "KZT"}
    currency = ""
    for sign, code in codes.items():
        if sign in low:
            currency = code
            break
    return (cents, currency)


def links_of(rows: list[dict]) -> dict[str, int]:
    """Имя ссылки → её id: чтобы владелец называл ссылку словами. ЧИСТАЯ."""
    return {str(r["name"]).strip().lower(): int(r["link_id"]) for r in rows
            if str(r.get("name") or "").strip()}
