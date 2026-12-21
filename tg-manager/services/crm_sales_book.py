"""Книга продаж за месяц — черновик для бухгалтера (план CRM, Б1).

В начале месяца владелец получает в боте итог прошлого месяца по заказам:
сколько заказов, выручка, сколько оплачено и сколько ждёт оплаты, отмены —
по каждой валюте отдельно. Под итогом кнопка «Скачать книгу продаж»:
файл CSV со всеми заказами месяца, который можно отдать бухгалтеру.

Это черновик: Infragram ничего никуда не подаёт, отчётность владелец или
его бухгалтер проверяют и подают сами. Без ИИ: только SQL и арифметика.
"""
from __future__ import annotations

import asyncio
import io
import logging
from datetime import date
from typing import Optional

log = logging.getLogger(__name__)

SWEEP_EVERY_S = 1800.0
HOUR_FROM, HOUR_TO = 9, 12
DAY_TO = 5          # присылаем в первые дни месяца
PREF = "lead_reminder"

_STATUS = {"new": "новый", "confirmed": "подтверждён", "handoff": "у менеджера",
           "done": "выполнен", "cancelled": "отменён"}

_ORDERS_SQL = """
SELECT o.id, o.created_at, o.customer_name, o.customer_username, o.items,
       o.total_cents, COALESCE(o.discount_cents, 0) AS discount_cents, o.currency,
       o.status, o.paid_at, o.paid_amount, o.paid_currency
  FROM bot_sales_orders o
 WHERE o.owner_id = $1
   AND o.created_at >= ($2::date)::timestamp AT TIME ZONE $4
   AND o.created_at <  ($3::date)::timestamp AT TIME ZONE $4
 ORDER BY o.created_at, o.id
"""

# Владельцы, у кого сейчас 1–5 число и 9–12 утра по их времени, за прошлый
# месяц были заказы, а книга за него ещё не уходила. Отметка ставится здесь
# же: второй процесс владельца её не возьмёт.
_CLAIM_SQL = f"""
WITH o AS (
    SELECT x.owner_id, COALESCE(ns.tz, 'Europe/Moscow') AS tz
      FROM (SELECT DISTINCT owner_id FROM bot_sales_orders
             WHERE created_at > NOW() - INTERVAL '40 days') x
      LEFT JOIN notification_settings ns ON ns.user_id = x.owner_id
      LEFT JOIN crm_settings cs ON cs.owner_id = x.owner_id
     WHERE COALESCE(cs.sales_book, TRUE)
), due AS (
    SELECT o.owner_id, o.tz,
           (date_trunc('month', NOW() AT TIME ZONE o.tz) - INTERVAL '1 month')::date AS month
      FROM o
     WHERE EXTRACT(DAY FROM NOW() AT TIME ZONE o.tz) <= {DAY_TO}
       AND EXTRACT(HOUR FROM NOW() AT TIME ZONE o.tz) >= {HOUR_FROM}
       AND EXTRACT(HOUR FROM NOW() AT TIME ZONE o.tz) < {HOUR_TO}
)
INSERT INTO crm_sales_books (owner_id, month)
SELECT d.owner_id, d.month FROM due d
 WHERE EXISTS (SELECT 1 FROM bot_sales_orders b
                WHERE b.owner_id = d.owner_id
                  AND b.created_at >= d.month::timestamp AT TIME ZONE d.tz
                  AND b.created_at < (d.month + INTERVAL '1 month')::timestamp AT TIME ZONE d.tz)
 LIMIT 200
ON CONFLICT (owner_id, month) DO NOTHING
RETURNING owner_id, month
"""

_MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль",
           "август", "сентябрь", "октябрь", "ноябрь", "декабрь")


def month_bounds(month: date) -> tuple[date, date]:
    first = month.replace(day=1)
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first, nxt


def month_label(month: date) -> str:
    return f"{_MONTHS[month.month - 1]} {month.year}"


def _money(cents: int) -> str:
    return f"{cents / 100:,.2f}".replace(",", " ")


def _items(items) -> str:
    if isinstance(items, str):
        import json
        try:
            items = json.loads(items)
        except ValueError:
            return items
    out = []
    for it in items or []:
        if isinstance(it, dict):
            qty = it.get("qty") or 1
            out.append(f"{it.get('name') or 'товар'} × {qty}")
    return "; ".join(out)


def summary(rows: list[dict]) -> dict[str, dict]:
    """Итог по валютам. ЧИСТАЯ.

    Выручка — заказы без отмены; оплачено — что пришло по заказу (в валюте
    оплаты, если она указана, иначе в валюте заказа).
    """
    out: dict[str, dict] = {}
    for r in rows:
        cur = (r.get("currency") or "").upper() or "—"
        s = out.setdefault(cur, {"orders": 0, "revenue": 0, "paid": 0, "unpaid": 0, "cancelled": 0})
        if r.get("status") == "cancelled":
            s["cancelled"] += 1
            continue
        total = int(r.get("total_cents") or 0)
        s["orders"] += 1
        s["revenue"] += total
        if r.get("paid_at"):
            pcur = (r.get("paid_currency") or cur).upper()
            p = out.setdefault(pcur, {"orders": 0, "revenue": 0, "paid": 0, "unpaid": 0, "cancelled": 0})
            p["paid"] += int(r.get("paid_amount") or total)
        else:
            s["unpaid"] += total
    return out


def text(month: date, summ: dict[str, dict]) -> Optional[str]:
    """Сообщение владельцу. None — нечего сказать. ЧИСТАЯ."""
    lines = []
    for cur, s in sorted(summ.items()):
        if not (s["orders"] or s["cancelled"] or s["paid"]):
            continue
        part = [f"• {cur}: заказов {s['orders']}, выручка {_money(s['revenue'])}"]
        if s["paid"]:
            part.append(f"оплачено {_money(s['paid'])}")
        if s["unpaid"]:
            part.append(f"ждёт оплаты {_money(s['unpaid'])}")
        if s["cancelled"]:
            part.append(f"отмен {s['cancelled']}")
        lines.append(", ".join(part))
    if not lines:
        return None
    return (f"📒 <b>Книга продаж за {month_label(month)}</b>\n\n" + "\n".join(lines)
            + "\n\nЭто черновик для бухгалтера: проверьте цифры, отчётность подаёте вы сами. "
              "Файл со всеми заказами — по кнопке ниже.")


def to_csv(rows: list[dict]) -> bytes:
    """CSV для бухгалтера: одна строка на заказ. ЧИСТАЯ."""
    from services.security import safe_csv_writer

    buf = io.StringIO()
    w = safe_csv_writer(buf, delimiter=";")
    w.writerow(["Дата", "Заказ", "Клиент", "Товары", "Сумма", "Скидка", "Валюта",
                "Статус", "Оплачено", "Валюта оплаты", "Дата оплаты"])
    for r in rows:
        who = r.get("customer_name") or ""
        if r.get("customer_username"):
            who = f"{who} @{r['customer_username']}".strip()
        created = r.get("created_at")
        paid_at = r.get("paid_at")
        w.writerow([
            str(created)[:10] if created else "", r.get("id"), who, _items(r.get("items")),
            _money(int(r.get("total_cents") or 0)), _money(int(r.get("discount_cents") or 0)),
            (r.get("currency") or "").upper(), _STATUS.get(r.get("status"), r.get("status") or ""),
            _money(int(r["paid_amount"])) if paid_at and r.get("paid_amount") is not None else "",
            (r.get("paid_currency") or "").upper() if paid_at else "",
            str(paid_at)[:10] if paid_at else "",
        ])
    # BOM — чтобы Excel открыл кириллицу без вопросов.
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


async def orders(pool, owner_id: int, month: date) -> list[dict]:
    from services.crm_promises import owner_tz

    tz = await owner_tz(pool, owner_id)
    first, nxt = month_bounds(month)
    return [dict(r) for r in await pool.fetch(
        _ORDERS_SQL, int(owner_id), first, nxt, getattr(tz, "key", None) or str(tz))]


async def _with_team(pool, owner_id: int, month: date, msg: str) -> str:
    """Добавить расчёт по команде (services/crm_team_load), если он есть."""
    try:
        from services import crm_team_load
        from services.crm_promises import owner_tz

        tz = await owner_tz(pool, owner_id)
        first, nxt = month_bounds(month)
        block = crm_team_load.team_text(await crm_team_load.team_rows(
            pool, owner_id, first, nxt, getattr(tz, "key", None) or str(tz)))
    except Exception:
        log.debug("crm_sales_book: команда owner=%s", owner_id, exc_info=True)
        return msg
    return f"{msg}\n\n{block}" if block else msg


def markup(month: date):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📥 Скачать книгу продаж", callback_data=f"crmbook:get:{month:%Y-%m}")],
        [InlineKeyboardButton(text="📊 Паспорт бизнеса за год", callback_data="crmbook:passport")],
        [InlineKeyboardButton(text="🗄 Все данные CRM (архив)", callback_data="crmbook:export")],
        [InlineKeyboardButton(text="Не присылать", callback_data="crmbook:off")],
    ])


async def send_due(pool) -> int:
    """Один обход: сколько книг поставлено в доставку."""
    from services import notify_outbox

    sent = 0
    for r in await pool.fetch(_CLAIM_SQL):
        owner, month = int(r["owner_id"]), r["month"]
        if isinstance(month, str):
            month = date.fromisoformat(month[:10])
        try:
            msg = text(month, summary(await orders(pool, owner, month)))
        except Exception:
            log.warning("crm_sales_book: книгу owner=%s не собрать", owner, exc_info=True)
            msg = None
        if msg:
            msg = await _with_team(pool, owner, month, msg)
        if msg and await notify_outbox.enqueue(pool, owner, PREF, msg, markup(month)):
            sent += 1
            continue
        if msg:
            # Очередь не взяла — снять отметку, следующий обход повторит.
            await pool.execute("DELETE FROM crm_sales_books WHERE owner_id = $1 AND month = $2", owner, month)
    if sent:
        log.info("crm_sales_book: книг отправлено %s", sent)
    return sent


async def set_enabled(pool, owner_id: int, enabled: bool) -> None:
    await pool.execute(
        "INSERT INTO crm_settings (owner_id, sales_book) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET sales_book = EXCLUDED.sales_book",
        int(owner_id), bool(enabled))


async def run(pool, bot=None) -> None:
    log.info("crm_sales_book: starting")
    while True:
        try:
            await send_due(pool)
        except Exception:
            log.exception("crm_sales_book: обход не удался")
        await asyncio.sleep(SWEEP_EVERY_S)
