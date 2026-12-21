"""Холдинг из точек: сравнение ботов-продавцов владельца за неделю (план CRM, П8).

ЗАЧЕМ. У владельца бывает несколько ботов-продавцов — каждый бот это точка
или отдельный магазин. По одной точке не видно, хорошо она работает или
плохо: видно только рядом с другими. Раз в неделю, в сводке «Неделя в CRM»,
CRM ставит точки рядом: сколько новых диалогов, сколько заказов, на какую
сумму и какая доля диалогов дошла до заказа. Если одна точка закрывает
заявки заметно хуже лучшей, строка говорит, куда посмотреть.

ПРАВИЛА.
* Только диалоги и заказы ботов самого владельца (owner_id), без ИИ:
  SQL и арифметика.
* Строка появляется, только если за 7 дней активны две точки или больше.
  Активна — был хотя бы один новый диалог или заказ.
* Заказы — все, кроме отменённых. Выручка — в основной валюте недели
  (валюта, в которой больше всего заказов); заказы в других валютах
  считаются в штуках, но не в сумме.
* Конверсия — заказы недели / новые диалоги недели.
* Слабую точку называем, только если её конверсия не больше половины
  лучшей и у неё не меньше MIN_DIALOGS диалогов — на малых числах
  разница случайна.
* Клиентам отсюда не уходит ничего: строка в сводке владельцу.
"""
from __future__ import annotations

import html
from typing import Optional

MIN_DIALOGS = 10   # диалогов у точки, чтобы называть её слабой
MAX_POINTS = 5     # столько точек показываем в строке, остальные — числом

_POINTS_SQL = """
WITH d AS (
  SELECT bot_id, COUNT(*) AS dialogs
    FROM bot_sales_dialogs
   WHERE owner_id = $1 AND created_at > NOW() - INTERVAL '7 days'
   GROUP BY bot_id
), o AS (
  SELECT bot_id, UPPER(currency) AS currency, COUNT(*) AS orders, SUM(total_cents) AS cents
    FROM bot_sales_orders
   WHERE owner_id = $1 AND status <> 'cancelled' AND created_at > NOW() - INTERVAL '7 days'
   GROUP BY bot_id, UPPER(currency)
)
SELECT COALESCE(d.bot_id, o.bot_id) AS bot_id, b.username,
       COALESCE(d.dialogs, 0) AS dialogs, o.currency,
       COALESCE(o.orders, 0) AS orders, COALESCE(o.cents, 0) AS cents
  FROM d FULL JOIN o ON o.bot_id = d.bot_id
  LEFT JOIN managed_bots b ON b.bot_id = COALESCE(d.bot_id, o.bot_id) AND b.added_by = $1
"""


def points_from_rows(rows: list[dict]) -> list[dict]:
    """Строки SQL (точка × валюта) → точки. ЧИСТАЯ."""
    by: dict = {}
    for r in rows:
        bid = int(r["bot_id"])
        p = by.setdefault(bid, {"bot_id": bid, "username": r.get("username"),
                                "dialogs": int(r.get("dialogs") or 0), "orders": 0, "revenue": {}})
        n = int(r.get("orders") or 0)
        p["orders"] += n
        cur = (r.get("currency") or "").upper()
        if cur and n:
            got = p["revenue"].get(cur, (0, 0))
            p["revenue"][cur] = (got[0] + n, got[1] + int(r.get("cents") or 0))
    return list(by.values())


def name(p: dict) -> str:
    """Имя точки: @username бота или «бот №id». ЧИСТАЯ."""
    u = str(p.get("username") or "").strip().lstrip("@")
    return "@" + html.escape(u) if u else f"бот №{int(p['bot_id'])}"


def compare(points: list[dict]) -> Optional[dict]:
    """Сравнение активных точек. None — активных точек меньше двух. ЧИСТАЯ.

    points — [{bot_id, username, dialogs, orders, revenue: {валюта: (заказов, центов)}}]."""
    active = [p for p in points if int(p.get("dialogs") or 0) > 0 or int(p.get("orders") or 0) > 0]
    if len(active) < 2:
        return None
    by_cur: dict = {}
    for p in active:
        for cur, (n, cents) in (p.get("revenue") or {}).items():
            got = by_cur.get(cur, (0, 0))
            by_cur[cur] = (got[0] + n, got[1] + cents)
    main = max(by_cur, key=lambda c: (by_cur[c][0], by_cur[c][1], c)) if by_cur else None
    out = []
    for p in active:
        dialogs, orders = int(p.get("dialogs") or 0), int(p.get("orders") or 0)
        conv = orders / dialogs if dialogs else None
        cents = (p.get("revenue") or {}).get(main, (0, 0))[1] if main else 0
        out.append({"bot_id": p["bot_id"], "name": name(p), "dialogs": dialogs,
                    "orders": orders, "cents": int(cents), "conv": conv})
    out.sort(key=lambda x: (-x["orders"], -x["dialogs"], x["bot_id"]))
    convs = [x for x in out if x["conv"] is not None]
    weak = None
    if len(convs) >= 2:
        best = max(convs, key=lambda x: x["conv"])
        low = min(convs, key=lambda x: (x["conv"], -x["dialogs"]))
        if (best["conv"] > 0 and low is not best and low["dialogs"] >= MIN_DIALOGS
                and low["conv"] <= best["conv"] / 2):
            weak = low
    return {"points": out, "currency": main, "weak": weak}


def _pct(conv: Optional[float]) -> str:
    return f" ({min(100, round(conv * 100))}%)" if conv is not None else ""


def _money(cents: int, cur: Optional[str]) -> str:
    if not cents or not cur:
        return ""
    return ", " + f"{round(cents / 100):,}".replace(",", " ") + f" {html.escape(cur)}"


def _orders_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "заказ"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "заказа"
    return "заказов"


def _dialogs_word(n: int) -> str:
    return "диалога" if n % 10 == 1 and n % 100 != 11 else "диалогов"


def line(points: list[dict]) -> Optional[str]:
    """Строка недельной сводки «по точкам». None — точек меньше двух. ЧИСТАЯ."""
    c = compare(points)
    if not c:
        return None
    parts = []
    for i, x in enumerate(c["points"][:MAX_POINTS]):
        if i == 0:
            body = (f"{x['orders']} {_orders_word(x['orders'])} из "
                    f"{x['dialogs']} {_dialogs_word(x['dialogs'])}")
        else:
            body = f"{x['orders']} из {x['dialogs']}"
        parts.append(f"{x['name']} — {body}{_pct(x['conv'])}{_money(x['cents'], c['currency'])}")
    rest = len(c["points"]) - MAX_POINTS
    tail = f"; и ещё {rest}" if rest > 0 else ""
    text = "🏬 По точкам за неделю: " + "; ".join(parts) + tail + "."
    if c["weak"]:
        text += f" Точка {c['weak']['name']} закрывает заявки реже других — посмотрите её ответы."
    return text


async def report(pool, owner_id: int) -> list[dict]:
    """Точки владельца за 7 дней — один запрос."""
    return points_from_rows([dict(r) for r in await pool.fetch(_POINTS_SQL, int(owner_id))])
