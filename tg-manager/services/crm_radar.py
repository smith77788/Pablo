"""Радар кризиса и сезонная подсказка — строка в недельной сводке «Неделя в CRM».

ЗАЧЕМ. Владелец малого магазина замечает спад, когда месяц уже потерян:
реклама перестала приводить людей, бот сломался, цены отпугнули. А к сезону
он узнаёт, что хит кончился, когда его уже спрашивают. Раз в неделю CRM
сравнивает цифры сама и говорит одним-двумя предложениями, без тревоги:
только факты и что стоит проверить.

РАДАР. Последние 14 дней против среднего 14-дневного окна за 8 недель до
них (56 дней перед ними, делённые на 4), по ботам-продавцам владельца:
* новые диалоги бота (bot_sales_dialogs.created_at);
* заказы, кроме отменённых (bot_sales_orders, status <> 'cancelled');
* выручка в основной валюте — в той, в которой больше всего заказов.
Строка появляется, только если хоть одна цифра упала на 30% и больше, а её
база осмысленна: в среднем от 10 диалогов (для диалогов) или от 5 заказов
(для заказов и выручки) за 14 дней. Маленькие числа шумят — о них молчим.

СЕЗОН. Заказы (кроме отменённых) за этот же календарный месяц год назад и
следующий за ним — по поясу владельца. Если их было от 5, называем три
товара, которых взяли больше всего штук, и советуем заранее проверить
остатки.

Клиентам отсюда не уходит ничего: строка в сводке владельцу. Без ИИ.
"""
from __future__ import annotations

import html
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

log = logging.getLogger(__name__)

WINDOW_DAYS = 14
BASE_WINDOWS = 4                     # 56 дней базы = 4 окна по 14 дней
DROP_PCT = 30                        # падение от 30% — повод сказать
MIN_DIALOGS = 10                     # осмысленная база: диалогов в среднем за 14 дней
MIN_ORDERS = 5                       # осмысленная база: заказов в среднем за 14 дней
SEASON_MIN_ORDERS = 5
SEASON_TOP = 3

_DIALOGS_SQL = """
SELECT COUNT(*) FILTER (WHERE created_at > NOW() - INTERVAL '14 days') AS cur,
       COUNT(*) FILTER (WHERE created_at <= NOW() - INTERVAL '14 days') AS prev
  FROM bot_sales_dialogs
 WHERE owner_id = $1 AND created_at > NOW() - INTERVAL '70 days'
"""

_ORDERS_SQL = """
SELECT currency,
       COUNT(*) FILTER (WHERE created_at > NOW() - INTERVAL '14 days') AS cur_n,
       COUNT(*) FILTER (WHERE created_at <= NOW() - INTERVAL '14 days') AS prev_n,
       COALESCE(SUM(total_cents) FILTER (WHERE created_at > NOW() - INTERVAL '14 days'), 0) AS cur_cents,
       COALESCE(SUM(total_cents) FILTER (WHERE created_at <= NOW() - INTERVAL '14 days'), 0) AS prev_cents
  FROM bot_sales_orders
 WHERE owner_id = $1 AND status <> 'cancelled' AND created_at > NOW() - INTERVAL '70 days'
 GROUP BY currency
"""

_SEASON_SQL = """
SELECT created_at, items, status
  FROM bot_sales_orders
 WHERE owner_id = $1 AND status <> 'cancelled' AND created_at >= $2 AND created_at < $3
 ORDER BY created_at
 LIMIT 5000
"""

# Предложный падеж: «в декабре».
_MONTHS_IN = ("январе", "феврале", "марте", "апреле", "мае", "июне", "июле",
              "августе", "сентябре", "октябре", "ноябре", "декабре")


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def summarize(dialogs: Optional[dict], orders: list[dict]) -> dict:
    """Счётчики радара из строк запросов. ЧИСТАЯ.

    dialogs — {cur, prev}; orders — по валютам {currency, cur_n, prev_n,
    cur_cents, prev_cents}. prev — сумма за 56 дней базы, не среднее."""
    d = dialogs or {}
    out = {"dialogs": (_int(d.get("cur")), _int(d.get("prev"))),
           "orders": (sum(_int(r.get("cur_n")) for r in orders),
                      sum(_int(r.get("prev_n")) for r in orders)),
           "revenue": None}
    main = max(orders, key=lambda r: (_int(r.get("cur_n")) + _int(r.get("prev_n")), str(r.get("currency") or "")),
               default=None)
    if main and main.get("currency"):
        out["revenue"] = (_int(main.get("cur_cents")), _int(main.get("prev_cents")), str(main["currency"]))
    return out


def _dropped(cur: int, prev: int) -> bool:
    # cur <= база·(1 − 30%), база = prev / 4 — в целых числах, без округлений.
    return prev > 0 and cur * BASE_WINDOWS * 100 <= prev * (100 - DROP_PCT)


def _pct(cur: float, base: float) -> str:
    if base <= 0 or cur >= base:
        return ""
    return f" (−{round((base - cur) * 100 / base)}%)"


def _num(v: float) -> str:
    return f"{round(v):,}".replace(",", " ")


def radar_text(c: dict) -> Optional[str]:
    """Строка радара или None, если падения нет или база мала. ЧИСТАЯ."""
    d_cur, d_prev = c.get("dialogs") or (0, 0)
    o_cur, o_prev = c.get("orders") or (0, 0)
    rev = c.get("revenue")
    dialogs_ok = d_prev >= MIN_DIALOGS * BASE_WINDOWS
    orders_ok = o_prev >= MIN_ORDERS * BASE_WINDOWS
    rev_ok = orders_ok and rev is not None and rev[1] > 0

    drop = ((dialogs_ok and _dropped(d_cur, d_prev)) or (orders_ok and _dropped(o_cur, o_prev))
            or (rev_ok and _dropped(rev[0], rev[1])))
    if not drop:
        return None

    parts = []
    if dialogs_ok:
        base = d_prev / BASE_WINDOWS
        parts.append(f"новых диалогов {d_cur}, обычно около {_num(base)}{_pct(d_cur, base)}")
    if orders_ok:
        base = o_prev / BASE_WINDOWS
        parts.append(f"заказов {o_cur}, обычно около {_num(base)}{_pct(o_cur, base)}")
    if rev_ok:
        cur, base = rev[0] / 100, rev[1] / 100 / BASE_WINDOWS
        parts.append(f"выручка {_num(cur)} {html.escape(rev[2])}, обычно около {_num(base)}{_pct(cur, base)}")
    body = ". ".join([parts[0]] + [p[:1].upper() + p[1:] for p in parts[1:]])
    return (f"📉 Радар: за 2 недели {body}. "
            "Стоит проверить, что изменилось: реклама, цены, бот")


def _add_months(y: int, m: int, n: int) -> tuple[int, int]:
    i = y * 12 + (m - 1) + n
    return i // 12, i % 12 + 1


def season_window(now_local: datetime) -> tuple[datetime, datetime]:
    """[начало этого месяца год назад; начало месяца через два после него) —
    в поясе now_local. ЧИСТАЯ."""
    tz = now_local.tzinfo or timezone.utc
    y, m = now_local.year - 1, now_local.month
    ey, em = _add_months(y, m, 2)
    return datetime(y, m, 1, tzinfo=tz), datetime(ey, em, 1, tzinfo=tz)


def _items(raw) -> list:
    if isinstance(raw, (str, bytes)):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    return raw if isinstance(raw, list) else []


def _qty(v) -> int:
    if v is None or v == "":
        return 1
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 1


def _utc(at) -> Optional[datetime]:
    if at is None:
        return None
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError:
            return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


_STOCK_SQL = ("SELECT name, stock_qty FROM bot_sales_products "
              "WHERE owner_id = $1 AND is_active AND stock_qty IS NOT NULL LIMIT 2000")


def season_text(rows: list[dict], now_local: datetime,
                stock: Optional[dict[str, int]] = None) -> Optional[str]:
    """Сезонная подсказка по заказам прошлого года или None. ЧИСТАЯ.

    stock — остатки каталога {название в нижнем регистре: штук}. Если хит
    прошлого сезона на складе сейчас меньше, чем его продали год назад,
    подсказка называет цифры вместо «проверить остатки» (план CRM, Р5).

    rows — {created_at, items, status}; items — список {name, qty, price_cents}
    или его JSON-строка. Месяцы считаются в поясе now_local."""
    start, end = season_window(now_local)
    tz = start.tzinfo
    orders = 0
    qty: dict[str, int] = {}
    names: dict[str, str] = {}
    for r in rows:
        if str(r.get("status") or "") == "cancelled":
            continue
        at = _utc(r.get("created_at"))
        if at is None or not (start <= at.astimezone(tz) < end):
            continue
        orders += 1
        for it in _items(r.get("items")):
            if not isinstance(it, dict):
                continue
            name = " ".join(str(it.get("name") or "").split())
            n = _qty(it.get("qty"))
            if not name or n <= 0:
                continue
            key = name.lower()
            names.setdefault(key, name)
            qty[key] = qty.get(key, 0) + n
    if orders < SEASON_MIN_ORDERS or not qty:
        return None
    top = sorted(qty.items(), key=lambda kv: (-kv[1], kv[0]))[:SEASON_TOP]
    m1 = _MONTHS_IN[start.month - 1]
    m2 = _MONTHS_IN[(start.month % 12)]
    listed = ", ".join(f"{html.escape(names[k])} ({n})" for k, n in top)
    short = [f"{html.escape(names[k])} — {stock[k]} из {n}" for k, n in top
             if stock and k in stock and stock[k] < n]
    tail = ("На складе меньше, чем продали тогда: " + ", ".join(short)) if short \
        else "Стоит заранее проверить остатки"
    return f"📅 Сезон: год назад в {m1} и {m2} лучше всего брали: {listed}. {tail}"


async def radar(pool, owner_id: int) -> Optional[str]:
    dialogs = await pool.fetchrow(_DIALOGS_SQL, int(owner_id))
    orders = [dict(r) for r in await pool.fetch(_ORDERS_SQL, int(owner_id))]
    return radar_text(summarize(dict(dialogs) if dialogs else None, orders))


async def season(pool, owner_id: int, now: Optional[datetime] = None) -> Optional[str]:
    tz = timezone.utc
    try:
        from services.crm_promises import owner_tz
        tz = await owner_tz(pool, int(owner_id))
    except Exception:
        log.debug("crm_radar: пояс owner=%s", owner_id, exc_info=True)
    now_local = (now or datetime.now(timezone.utc)).astimezone(tz)
    start, end = season_window(now_local)
    # Границы с запасом в сутки: точный отбор по поясу — в season_text.
    rows = await pool.fetch(_SEASON_SQL, int(owner_id),
                            start.astimezone(timezone.utc) - timedelta(days=1),
                            end.astimezone(timezone.utc) + timedelta(days=1))
    stock = None
    try:
        stock = {" ".join(str(r["name"] or "").split()).lower(): int(r["stock_qty"])
                 for r in await pool.fetch(_STOCK_SQL, int(owner_id))
                 if r.get("name") and r.get("stock_qty") is not None}
    except Exception:
        log.debug("crm_radar: остатки owner=%s", owner_id, exc_info=True)
    return season_text([dict(r) for r in rows], now_local, stock)


async def line(pool, owner_id: int) -> Optional[str]:
    """Радар и сезон одной строкой для сводки; None — сказать нечего.
    Каждая часть fail-soft: без неё строка короче."""
    parts = []
    try:
        parts.append(await radar(pool, owner_id))
    except Exception:
        log.warning("crm_radar: радар owner=%s", owner_id, exc_info=True)
    try:
        parts.append(await season(pool, owner_id))
    except Exception:
        log.warning("crm_radar: сезон owner=%s", owner_id, exc_info=True)
    text = "\n".join(p for p in parts if p)
    return text or None
