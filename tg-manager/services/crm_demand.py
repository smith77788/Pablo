"""Спрос голосами клиентов: что просят разные люди и растёт ли это.

ЗАЧЕМ. Утренний план каждый день показывает открытые просьбы «Просили,
а у вас нет» — это список дел на сегодня. Но перед закупкой владельцу
нужен другой взгляд: сколько РАЗНЫХ клиентов просили одно и то же за
месяц и больше ли, чем месяцем раньше. Один настойчивый клиент — не спрос;
семь разных — повод закупить. Здесь раз в неделю, в сводке «Неделя в CRM»,
появляется строка «🗳 Спрос голосами клиентов» с проверкой спроса до
вложений и готовым черновиком запроса цены поставщику.

ПРАВИЛА.
* Только реестр желаний crm_wishes: просьбы из переписки самого бизнеса.
* Окно — 30 дней (открытые и выполненные просьбы, без отброшенных),
  сравнение — с предыдущими 30 днями. Похожие названия сводятся
  нормализацией: нижний регистр, без лишних пробелов.
* В строку попадают до 3 товаров, которые просили не меньше MIN_CLIENTS
  разных клиентов. Если просили дешевле — медиана желаемой цены.
* Черновик поставщику — только текст для владельца: он сам решает,
  отправлять ли и кому. Infragram его не отправляет. Клиентам отсюда
  не уходит ничего.
* Без ИИ: SQL и арифметика.
"""
from __future__ import annotations

import html
import logging
import re
from collections import Counter
from statistics import median
from typing import Optional

log = logging.getLogger(__name__)

WINDOW_DAYS = 30
MIN_CLIENTS = 3
TOP = 3

_ROWS_SQL = """
SELECT item, kind, want_price, contact_id::text AS contact_id,
       created_at > NOW() - INTERVAL '30 days' AS is_now
  FROM crm_wishes
 WHERE owner_id = $1 AND status IN ('open', 'done')
   AND created_at > NOW() - INTERVAL '60 days'
 LIMIT 20000
"""

_SPACES = re.compile(r"\s+")


def _collapse(item) -> str:
    return _SPACES.sub(" ", str(item or "")).strip()


def normalize(item) -> str:
    """Ключ группы: нижний регистр, без крайних и двойных пробелов. ЧИСТАЯ."""
    return _collapse(item).lower()


def _price(v) -> Optional[float]:
    try:
        p = float(v)
    except (TypeError, ValueError):
        return None
    return p if p > 0 else None


def groups(rows_now: list[dict], rows_prev: list[dict]) -> list[dict]:
    """Товары, которые просили от MIN_CLIENTS разных клиентов, крупные первыми.

    [{'item', 'clients', 'prev', 'price'}]: item — самое частое написание,
    clients — разных клиентов за окно, prev — за прошлое окно, price —
    медиана желаемой цены у просьб «дешевле» или None. ЧИСТАЯ.
    """
    who: dict[str, set] = {}
    names: dict[str, Counter] = {}
    prices: dict[str, list[float]] = {}
    for r in rows_now:
        key = normalize(r.get("item"))
        if not key or not r.get("contact_id"):
            continue
        who.setdefault(key, set()).add(str(r["contact_id"]))
        names.setdefault(key, Counter())[_collapse(r.get("item"))] += 1
        p = _price(r.get("want_price")) if r.get("kind") == "price" else None
        if p is not None:
            prices.setdefault(key, []).append(p)
    before: dict[str, set] = {}
    for r in rows_prev:
        key = normalize(r.get("item"))
        if key in who and r.get("contact_id"):
            before.setdefault(key, set()).add(str(r["contact_id"]))
    out = []
    for key, clients in who.items():
        if len(clients) < MIN_CLIENTS:
            continue
        best = sorted(names[key].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        out.append({"item": best, "clients": len(clients),
                    "prev": len(before.get(key, ())),
                    "price": median(prices[key]) if prices.get(key) else None})
    out.sort(key=lambda g: (-g["clients"], -(g["clients"] - g["prev"]), normalize(g["item"])))
    return out


def _num(v: float) -> str:
    v = round(float(v), 2)
    return str(int(v)) if v == int(v) else f"{v:.2f}".rstrip("0")


def _clients(n: int) -> str:
    n = int(n)
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} клиент"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} клиента"
    return f"{n} клиентов"


def draft(g: dict) -> str:
    """Черновик запроса цены поставщику (владелец отправляет сам). ЧИСТАЯ."""
    return (f"Здравствуйте! Подскажите цену и срок поставки на «{html.escape(g['item'])}», "
            f"нужно около {int(g['clients'])} шт.")


def line(gs: list[dict]) -> Optional[str]:
    """Строка недельной сводки; None — сказать нечего. ЧИСТАЯ."""
    if not gs:
        return None
    parts = []
    for g in gs[:TOP]:
        s = f"«{html.escape(g['item'])}» — {_clients(g['clients'])}"
        extra = []
        if g.get("prev") != g["clients"]:
            extra.append(f"было {g.get('prev') or 0}")
        if g.get("price") is not None:
            extra.append(f"хотят дешевле, около {_num(g['price'])}")
        parts.append(s + (f" ({', '.join(extra)})" if extra else ""))
    return ("🗳 Спрос голосами клиентов за месяц: " + ", ".join(parts)
            + f"\nЧерновик поставщику — отправляете сами, Infragram его не отправляет: {draft(gs[0])}")


async def demand_line(pool, owner_id: int) -> Optional[str]:
    rows = [dict(r) for r in await pool.fetch(_ROWS_SQL, int(owner_id))]
    now = [r for r in rows if r.get("is_now")]
    prev = [r for r in rows if not r.get("is_now")]
    return line(groups(now, prev))
