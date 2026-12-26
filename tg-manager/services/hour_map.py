"""Изобретение №33 «Карта потерь по часам».

Вечер съедает заказы: клиенты пишут, когда у бизнеса никого нет, и уходят
молча. Увидеть это нельзя — в отчётах видна выручка, а не те часы, в которые
её не стало.

Здесь неделя разложена по часам: сколько в каждый час приходит клиентов,
сколько из них покупает и насколько этот час хуже лучших часов самого
бизнеса. Разница и есть потеря.

Что здесь честно:

* всё считается **по собственным числам бизнеса**: его клиенты, его заказы,
  его средний чек. Никаких отраслевых «в среднем по рынку»;
* потеря — **оценка, и названа оценкой**: «если бы в этот час покупали так
  же часто, как в лучшие часы». Это не обещание денег;
* час, по которому мало данных, **не оценивается вовсе** и так и помечен:
  по трём диалогам вывода не делают;
* суммы **по валютам**: чек в другой валюте в оценку этого часа не идёт;
* лучший час берётся не один, а **верхняя треть часов** — иначе случайная
  удача одного часа становится мерилом для всех;
* время считается в часовом поясе владельца, иначе «вечер» — чужой.
"""
from __future__ import annotations

import logging
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

DAYS = 56               # четыре недели ещё слишком случайны, восемь — уже нет
MIN_DIALOGS = 8         # меньше — час не оценивается
TOP_SHARE = 1 / 3       # верхняя треть часов как мерило
SHOW = 6
DOW = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота",
       "воскресенье")


def _tz_offset(persona: dict | None) -> int:
    try:
        return int((persona or {}).get("tz_offset") or 0)
    except (TypeError, ValueError):
        return 0


def _slot(at, offset: int) -> tuple[int, int]:
    """Момент → (день недели, час) в часовом поясе владельца."""
    import datetime as _dt
    if at is None:
        return (0, 0)
    moment = at + _dt.timedelta(hours=int(offset))
    return (moment.weekday(), moment.hour)


async def persona_of(pool, owner_id: int) -> Optional[dict]:
    from services import bot_sales_persona as bsp
    personas = await bsp.list_personas(pool, int(owner_id))
    active = [p for p in personas if p.get("is_active")]
    return (active or personas or [None])[0]


async def raw_counts(pool, owner_id: int, offset: int,
                     days: int = DAYS) -> dict[tuple[int, int], dict]:
    """По каждому часу недели: диалогов, заказов и сумма по валютам."""
    out: dict[tuple[int, int], dict] = {}
    dialogs = await pool.fetch(
        "SELECT created_at FROM bot_sales_dialogs WHERE owner_id=$1"
        f" AND created_at > NOW() - ($2 || ' days')::interval", int(owner_id),
        str(int(days)))
    for row in dialogs:
        slot = _slot(dict(row)["created_at"], offset)
        cell = out.setdefault(slot, {"dialogs": 0, "orders": 0, "money": {}})
        cell["dialogs"] += 1
    orders = await pool.fetch(
        "SELECT created_at, total_cents, currency FROM bot_sales_orders"
        " WHERE owner_id=$1 AND status <> 'cancelled'"
        f" AND created_at > NOW() - ($2 || ' days')::interval", int(owner_id),
        str(int(days)))
    for row in orders:
        data = dict(row)
        slot = _slot(data["created_at"], offset)
        cell = out.setdefault(slot, {"dialogs": 0, "orders": 0, "money": {}})
        cell["orders"] += 1
        code = (data.get("currency") or "").upper() or "?"
        cell["money"][code] = cell["money"].get(code, 0) + int(data.get("total_cents") or 0)
    return out


def average_check(cells: dict[tuple[int, int], dict]) -> dict[str, int]:
    """Средний чек ПО ВАЛЮТАМ: чеки разных валют не смешиваются. ЧИСТАЯ."""
    money: dict[str, int] = {}
    count: dict[str, int] = {}
    for cell in cells.values():
        orders = int(cell.get("orders") or 0)
        paid = cell.get("money") or {}
        for code, total in paid.items():
            money[code] = money.get(code, 0) + int(total)
            # Заказы часа делим между валютами этого часа: иначе чек выйдет
            # средним по часам, а не по заказам.
            count[code] = count.get(code, 0) + max(1, orders // max(1, len(paid)))
    return {code: int(money[code] / max(1, count[code])) for code in money}


def hours(cells: dict[tuple[int, int], dict]) -> list[dict]:
    """Часы недели с долей покупок. Час без данных не оценивается. ЧИСТАЯ."""
    out = []
    for slot, cell in cells.items():
        dialogs = int(cell.get("dialogs") or 0)
        orders = int(cell.get("orders") or 0)
        enough = dialogs >= MIN_DIALOGS
        out.append({"dow": slot[0], "hour": slot[1], "dialogs": dialogs,
                    "orders": orders, "enough": enough,
                    "share": (orders / dialogs) if (enough and dialogs) else None})
    return sorted(out, key=lambda r: (r["dow"], r["hour"]))


def good_share(rows: list[dict]) -> Optional[float]:
    """Мерило — верхняя треть часов, а не один удачный час. ЧИСТАЯ."""
    known = sorted((r["share"] for r in rows if r["share"] is not None), reverse=True)
    if len(known) < 3:
        return None
    top = known[:max(1, int(len(known) * TOP_SHARE))]
    return sum(top) / len(top)


def losses(rows: list[dict], best: Optional[float],
           checks: dict[str, int]) -> list[dict]:
    """Оценка потери в каждом часу: чего не хватило до лучших часов. ЧИСТАЯ."""
    if best is None or not checks:
        return []
    code = sorted(checks, key=lambda c: -checks[c])[0]
    check = checks[code]
    out = []
    for row in rows:
        if row["share"] is None or row["share"] >= best:
            continue
        missed = (best - row["share"]) * row["dialogs"]
        if missed < 1:
            continue
        out.append({**row, "missed": missed, "cents": int(missed * check),
                    "currency": code})
    return sorted(out, key=lambda r: -r["cents"])


def _money(cents: int, code: str) -> str:
    return f"{cents / 100:,.0f}".replace(",", " ") + f" {code}"


def map_text(rows: list[dict], best: Optional[float], checks: dict[str, int],
             top: list[dict]) -> str:
    """Экран карты потерь. Оценка названа оценкой."""
    if not rows:
        return ("<b>🕐 Карта потерь по часам</b>\n\nЗа восемь недель диалогов "
                "почти не было — считать не из чего.")
    thin = [r for r in rows if not r["enough"]]
    L = ["<b>🕐 Карта потерь по часам</b>", ""]
    if best is None or not checks:
        L.append("Данных пока мало: чтобы сравнивать часы между собой, нужно "
                 "хотя бы три часа недели, где клиентов было достаточно. "
                 "Ничего не выдумываю.")
        return "\n".join(L)
    L.append(f"В лучшие часы покупает {best * 100:.0f} из 100 написавших. "
             "Ниже — часы, где этого не случилось.")
    L.append("")
    if not top:
        L.append("Часов заметно хуже лучших не нашлось: неделя ровная.")
    for row in top[:SHOW]:
        L.append(f"• {DOW[row['dow']]}, {row['hour']:02d}:00 — "
                 f"клиентов {row['dialogs']}, покупок {row['orders']}; "
                 f"упущено примерно {row['missed']:.0f} заказов, "
                 f"{_money(row['cents'], row['currency'])}")
    L.append("")
    L.append("Это <b>оценка по вашим же числам</b>: сколько было бы, если бы в "
             "этот час покупали так же часто, как в ваши лучшие часы. Не "
             "обещание денег, а место, куда стоит поставить человека.")
    if thin:
        L.append(f"Часов, где клиентов было меньше {MIN_DIALOGS}, не оцениваю "
                 f"вовсе: их {len(thin)}.")
    return "\n".join(L)


async def report(pool, owner_id: int) -> dict:
    """Карта потерь владельца целиком."""
    persona = await persona_of(pool, int(owner_id))
    offset = _tz_offset(persona)
    cells = await raw_counts(pool, int(owner_id), offset)
    rows = hours(cells)
    checks = average_check(cells)
    best = good_share(rows)
    return {"rows": rows, "best": best, "checks": checks,
            "top": losses(rows, best, checks), "offset": offset}


def shift_hint(top: list[dict]) -> str:
    """Куда поставить ещё одного человека — по тем же числам, без обещаний."""
    if not top:
        return ""
    worst = top[0]
    return (f"Больше всего теряется в {DOW[worst['dow']]} около "
            f"{worst['hour']:02d}:00. Если в этот час будет кому отвечать, "
            "вернуть можно примерно "
            + _money(worst["cents"], worst["currency"])
            + " в неделю — при тех же числах, что были.")


def digest_text(data: dict) -> str:
    text = map_text(data.get("rows") or [], data.get("best"),
                    data.get("checks") or {}, data.get("top") or [])
    hint = shift_hint(data.get("top") or [])
    return text + ("\n\n" + escape(hint) if hint else "")
